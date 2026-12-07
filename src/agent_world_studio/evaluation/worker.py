"""Private stdio connection from one Halo attempt to its Studio session."""

import argparse
import json
import sys

from ..runtime.bundle import load_bundle
from ..runtime.episode import open_episode


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle")
    parser.add_argument("revision")
    parser.add_argument("scenario")
    args = parser.parse_args()
    bundle = load_bundle(args.bundle)
    if bundle.manifest.bundle_revision != args.revision:
        raise ValueError("Worker bundle revision mismatch")
    with open_episode(bundle, args.scenario) as episode:
        print(json.dumps({"ready": args.scenario}), flush=True)
        for line in sys.stdin:
            request = json.loads(line)
            match request["method"]:
                case "call":
                    result = episode.session.execute(
                        request["tool"], request["arguments"]
                    )
                    response = result.model_dump(mode="json")
                case "grade":
                    grade = episode.grade()
                    response = episode.diagnostics(grade) | {"score": grade.score}
                case _:
                    raise ValueError("Unknown worker method")
            print(json.dumps(response, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
