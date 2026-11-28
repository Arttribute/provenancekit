#!/usr/bin/env python3
"""Run a ProvenanceKit build with temporary egress for its private subnets."""

import argparse
import json
import subprocess
import time

STACK = "provenancekit-api-bootstrap"
PROJECT = "provenancekit-api-production"
PARAMETER = "EnableBuildNatGateway"
TERMINAL = {"SUCCEEDED", "FAILED", "FAULT", "STOPPED", "TIMED_OUT"}
CONNECTIVITY_PROBE = {
    "version": 0.2,
    "phases": {
        "build": {
            "commands": [
                'aws ecr get-login-password --region "$AWS_REGION" > /dev/null',
                "curl --fail --silent --show-error --max-time 15 "
                "https://registry.npmjs.org/-/ping > /dev/null",
                "python3 -c 'import os, socket; "
                'socket.create_connection((os.environ["DATABASE_HOST"], '
                'int(os.environ["DATABASE_PORT"])), timeout=10).close()\'',
            ],
        }
    },
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--region", default="eu-west-1")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--source-version", help="Version ID of the uploaded source ZIP")
    action.add_argument("--check", action="store_true", help="Verify registry/DB connectivity only")
    args = parser.parse_args()
    prefix = ["aws", "--region", args.region, "--output", "json", "--no-cli-pager"]

    def aws(*command):
        output = subprocess.check_output([*prefix, *command], text=True)
        return json.loads(output) if output.strip() else None

    def describe_stack():
        return aws("cloudformation", "describe-stacks", "--stack-name", STACK)["Stacks"][0]

    def build_is_active():
        ids = aws("codebuild", "list-builds-for-project", "--project-name", PROJECT,
                  "--no-paginate")["ids"]
        if not ids:
            return False
        builds = aws("codebuild", "batch-get-builds", "--ids", *ids)["builds"]
        return any(build["buildStatus"] not in TERMINAL for build in builds)

    def set_egress(value):
        current = describe_stack()
        params = [
            {"ParameterKey": PARAMETER, "ParameterValue": value}
            if parameter["ParameterKey"] == PARAMETER
            else {"ParameterKey": parameter["ParameterKey"], "UsePreviousValue": True}
            for parameter in current["Parameters"]
        ]
        request = {
            "StackName": STACK,
            "UsePreviousTemplate": True,
            "Parameters": params,
            "Capabilities": current.get("Capabilities", []),
        }
        aws("cloudformation", "update-stack", "--cli-input-json", json.dumps(request))
        print(f"Waiting for build egress to be set to {value}.", flush=True)
        subprocess.run([*prefix, "cloudformation", "wait", "stack-update-complete",
                        "--stack-name", STACK], check=True)

    current = describe_stack()
    if current["StackStatus"] not in {"UPDATE_COMPLETE", "CREATE_COMPLETE"}:
        parser.error(f"stack status is {current['StackStatus']}")
    params = {item["ParameterKey"]: item["ParameterValue"] for item in current["Parameters"]}
    if PARAMETER not in params:
        parser.error("install the build egress parameter in the bootstrap stack first")
    if build_is_active():
        parser.error("a build is already active")
    temporary = params[PARAMETER] == "false"
    if temporary:
        set_egress("true")

    build_args = ["--project-name", PROJECT]
    if args.check:
        build_args += ["--source-type-override", "NO_SOURCE", "--artifacts-override", "type=NO_ARTIFACTS",
                       "--buildspec-override", json.dumps(CONNECTIVITY_PROBE), "--timeout-in-minutes-override", "5"]
    else:
        build_args += ["--source-version", args.source_version]

    status = None
    try:
        build = aws("codebuild", "start-build", *build_args)["build"]
        print(f"Started {build['id']}.", flush=True)
        while status not in TERMINAL:
            time.sleep(10)
            found = aws("codebuild", "batch-get-builds", "--ids", build["id"])["builds"]
            if found:
                status = found[0]["buildStatus"]
        print(f"Build status: {status}.", flush=True)
    finally:
        if temporary and status in TERMINAL and not build_is_active():
            set_egress("false")
        elif temporary:
            print("Build egress is still enabled. Check build status before removing it.", flush=True)
    return 0 if status == "SUCCEEDED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
