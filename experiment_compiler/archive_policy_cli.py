"""Shared CLI options for verifier and runner archive budgets."""
from __future__ import annotations

import argparse
from dataclasses import replace

from .archive_policy import PackageError, PackageReadPolicy


_OPTIONS = {
    "max_member_bytes": "maximum expanded bytes for one archive member",
    "max_total_bytes": "maximum expanded bytes across all archive members",
    "max_members": "maximum archive member count, including the manifest",
    "max_compression_ratio": "maximum expanded-to-compressed ratio per archive member",
}
ARCHIVE_POLICY_OPTIONS = frozenset(name.replace("_", "-") for name in _OPTIONS)


def _positive_integer(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("expected a positive integer") from exc
    if parsed <= 0:
        raise argparse.ArgumentTypeError("expected a positive integer")
    return parsed


def add_archive_policy_options(parser: argparse.ArgumentParser) -> None:
    group = parser.add_argument_group("optional local archive resource policy")
    group.add_argument("--no-budgets", action="store_true",
                       help="disable local archive resource budgets (operator use for trusted inputs)")
    group.add_argument("--conservative-budgets", action="store_true", help=argparse.SUPPRESS)
    for name, help_text in _OPTIONS.items():
        group.add_argument("--" + name.replace("_", "-"), type=_positive_integer, help=help_text)


def archive_policy_from_args(args: argparse.Namespace) -> PackageReadPolicy | None:
    explicit = {name: getattr(args, name, None) for name in _OPTIONS if getattr(args, name, None) is not None}
    if getattr(args, "no_budgets", False):
        if explicit:
            raise PackageError("--no-budgets cannot be combined with explicit archive budgets")
        return None
    return replace(PackageReadPolicy.conservative(), **explicit)
