#!/usr/bin/env python3
"""
Small helper for the run manifests (logs/<RUN_ID>/manifest.json).

    manifest.py set  <manifest.json> key=value [key=value ...]   create/update keys
    manifest.py get  <manifest.json> key                          print one value
    manifest.py find <logs dir> key=value [key=value ...]         exit 0 if a COMPLETE run matches

Values are stored as JSON when they parse as JSON (numbers, true/false),
otherwise as strings.
"""
import glob
import json
import os
import sys


def parse(pairs):
    result = {}
    for pair in pairs:
        key, _, raw = pair.partition("=")
        try:
            result[key] = json.loads(raw)
        except ValueError:
            result[key] = raw
    return result


def load(path):
    try:
        with open(path) as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {}


def main():
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    action, target = sys.argv[1], sys.argv[2]
    if action == "set":
        data = load(target)
        data.update(parse(sys.argv[3:]))
        os.makedirs(os.path.dirname(os.path.abspath(target)), exist_ok=True)
        with open(target, "w") as handle:
            json.dump(data, handle, indent=1)
            handle.write("\n")
    elif action == "get":
        print(load(target).get(sys.argv[3], ""))
    elif action == "find":
        wanted = parse(sys.argv[3:])
        for path in sorted(glob.glob(os.path.join(target, "*", "manifest.json"))):
            data = load(path)
            if data.get("status") == "complete" and all(data.get(k) == v for k, v in wanted.items()):
                print(data.get("run_id", path))
                sys.exit(0)
        sys.exit(1)
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
