"""Print a trace file as a tree: uv run python -m observability.show_trace <file> [trace_id]"""

import argparse
import datetime as dt
import io
import json
import sys
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

Span = dict[str, Any]


def read_spans(path: Path) -> list[Span]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def trace_id(span: Span) -> str:
    return str(span["context"]["trace_id"]).removeprefix("0x")


def _milliseconds(span: Span) -> float:
    start, end = (dt.datetime.fromisoformat(span[k]) for k in ("start_time", "end_time"))
    return (end - start).total_seconds() * 1000


def tree(spans: Sequence[Span]) -> Iterator[str]:
    known = {span["context"]["span_id"] for span in spans}
    ordered = sorted(spans, key=lambda span: str(span["start_time"]))

    def lines(span: Span, depth: int) -> Iterator[str]:
        pad = "  " * depth
        status = span["status"]["status_code"]
        service = span["resource"]["attributes"]["service.name"]
        yield f"{pad}{span['name']}  [{service}, {_milliseconds(span):.0f} ms, {status}]"
        for key, value in span["attributes"].items():
            yield f"{pad}    {key} = {value}"
        for child in ordered:
            if child["parent_id"] == span["context"]["span_id"]:
                yield from lines(child, depth + 1)

    for span in ordered:
        if span["parent_id"] not in known:
            yield from lines(span, 0)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path)
    parser.add_argument("trace_id", nargs="?", help="the last trace in the file by default")
    args = parser.parse_args(argv)
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")
    spans = read_spans(args.file)
    wanted = args.trace_id or (trace_id(spans[-1]) if spans else "")
    found = [span for span in spans if trace_id(span) == wanted]
    if not found:
        print(f"no spans for trace {wanted!r} in {args.file}", file=sys.stderr)
        return 1
    print(f"trace_id: {wanted}")
    print("\n".join(tree(found)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
