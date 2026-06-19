"""CLI 自测：用真实样本验证 parser 输出。

用法：
    uv run python tools/parse_sample.py
    uv run python tools/parse_sample.py samples/Hyacine.ini
不传参时跑 samples/ 下全部 .ini。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.core.ini_parser import parse_ini  # noqa: E402


def dump(path: Path) -> None:
    doc = parse_ini(path)
    print(f"\n========== {path.name} ==========")
    print(f"encoding={doc.encoding}  line_ending={doc.line_ending!r}")
    print(
        f"has_active={doc.has_active}  has_constants={doc.has_constants}  "
        f"has_present={doc.has_present}"
    )
    print(f"existing_vars={sorted(doc.existing_vars)}")

    if doc.warnings:
        print("warnings:")
        for w in doc.warnings:
            print(f"  - {w}")

    if doc.constants:
        print(f"constants ({len(doc.constants)}):")
        for c in doc.constants:
            tag = "persist" if c.persist else "       "
            init = f"= {c.initial}" if c.initial is not None else "(no init)"
            print(f"  L{c.line_no:<4} {tag}  {c.name:<20} {init}")

    if doc.key_bindings:
        print(f"key_bindings ({len(doc.key_bindings)}):")
        for kb in doc.key_bindings:
            print(f"  L{kb.line_no:<4} [{kb.section}]")
            print(f"        condition={kb.condition!r}")
            print(f"        key={kb.key!r}  type={kb.type_!r}")
            print(f"        var={kb.var!r}  values={kb.values}")

    print(f"sections ({len(doc.sections)}):")
    for sec, calls in doc.sections.items():
        print(f"  [{sec}]  ({len(calls)} drawcalls)")
        for c in calls:
            mark = "🔒fixed" if c.fixed else "       "
            label = c.label or "<unnamed>"
            print(
                f"    {mark}  #{c.index_in_section:<2}  L{c.line_no:<4}  "
                f"label={label!r:<32}  args={c.raw_args}"
            )


def main(argv: list[str]) -> int:
    if argv:
        paths = [Path(p) for p in argv]
    else:
        paths = sorted((ROOT / "samples").glob("*.ini"))
    if not paths:
        print("no ini files found", file=sys.stderr)
        return 1
    for p in paths:
        dump(p)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
