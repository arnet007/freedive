"""CLI entry point: python -m learning."""

from __future__ import annotations

from .optimizer import format_spoken_summary, report_path, run_learning_cycle


def main() -> int:
    state = run_learning_cycle()
    print(format_spoken_summary(state))
    print(f"Report written to: {report_path()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
