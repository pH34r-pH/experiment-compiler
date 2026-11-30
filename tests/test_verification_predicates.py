"""Each verification predicate, condition by condition.

The package verifier trusts six small predicates to decide what a hostile archive may contain: ``safe_path``, ``unique_paths``,
``validate_header``, ``_verification_basis``, ``_validate_zip_inventory`` and ``_manifest_inventory``.  A single-fault mutation run
over the repository's own suite found that more than half of the faults injected into them were not noticed by any test (for
example ``validate_header`` was killed 25 times in 57), including whole clauses: non-string paths, the 1,024-character limit,
trailing dots and spaces.  Every case below states one condition and the refusal (or acceptance) it must produce, so that deleting
or inverting any condition fails a test.  Expected results are written from the documented contract, not read off the code.
"""
from __future__ import annotations

import stat
import unittest
import zipfile

from experiment_compiler import core
from experiment_compiler.core import (
    PackageError,
    _manifest_inventory,
    _validate_zip_inventory,
    _verification_basis,
    safe_path,
    unique_paths,
    validate_header,
)

SHA = "a" * 64
OTHER = "b" * 64
COMMIT = "1" * 40


def refuses(test: unittest.TestCase, call, pattern: str = "", msg: str = "") -> None:
    with test.assertRaisesRegex(PackageError, pattern, msg=msg):
        call()


# ---------------------------------------------------------------- safe_path
class SafePathTests(unittest.TestCase):
    def test_accepted_spellings_come_back_unchanged(self) -> None:
        for value in ("a", "a/b", "a.b", ".hidden", "a/.b", "a b", "a/b c", "é", "ａ", "a-b_c", "A/B", "x" * 255, "dir/file.tar.gz", "a/b/c/d/e", "éé"):
            with self.subTest(value=value[:20]):
                self.assertEqual(safe_path(value), value)

    def test_only_nonempty_strings_are_paths(self) -> None:
        for value in (5, None, b"a", ["a"], {"a": 1}, 1.5, True, "", 0):
            with self.subTest(value=value):
                refuses(self, lambda v=value: safe_path(v), "Unsafe or noncanonical")

    def test_the_total_length_limit_is_1024_characters(self) -> None:
        exactly = "/".join(["x" * 250] * 4 + ["x" * 20])  # 4 * 250 + 20 + 4 separators = 1,024
        self.assertEqual((len(exactly), safe_path(exactly)), (1024, exactly))
        refuses(self, lambda: safe_path(exactly + "x"), "Unsafe or noncanonical")  # 1,025
        refuses(self, lambda: safe_path("/".join(["x" * 100] * 11)), "Unsafe or noncanonical")  # 1,110 characters
        refuses(self, lambda: safe_path("x" * 1024), "Nonportable path component")  # within 1,024 but one component over 255 bytes

    def test_control_format_surrogate_and_separator_characters_are_refused_anywhere(self) -> None:
        for char in ("\x00", "\x07", "\x1f", "\x7f", "\u0085", "​", "‎", "‮", "﻿", "\ud800", "\udfff", " ", " "):
            for template in ("{}", "a{}", "{}a", "a/{}/b", "a/b{}"):
                with self.subTest(char=hex(ord(char)), template=template):
                    refuses(self, lambda v=template.format(char): safe_path(v), "Unsafe or noncanonical")

    def test_each_character_reserved_by_common_file_systems_is_refused(self) -> None:
        for char in '\\:*?"<>|':
            for template in ("a{}b", "{}a", "a{}", "d/{}x"):
                with self.subTest(char=char, template=template):
                    refuses(self, lambda v=template.format(char): safe_path(v), "Unsafe or noncanonical")

    def test_empty_dot_and_dotdot_components_are_refused_in_every_position(self) -> None:
        for value in ("/a", "a/", "a//b", "//a", "/", ".", "..", "./a", "a/.", "a/./b", "../a", "a/..", "a/../b", "a/b/..", ".../..", "a/b//"):
            with self.subTest(value=value):
                refuses(self, lambda v=value: safe_path(v), "Unsafe or noncanonical")
        for value in (".a", "a.b/c", "..a", "a..b", "...a", "a/..b"):
            with self.subTest(accepted=value):
                self.assertEqual(safe_path(value), value)

    def test_components_may_not_end_in_a_dot_or_a_space(self) -> None:
        for value in ("a.", "a ", "a/b.", "a/b ", "a./b", "a /b", " ", "a/ ", ".. ", "x. ", "x ."):
            with self.subTest(value=value):
                refuses(self, lambda v=value: safe_path(v), "Unsafe or noncanonical")
        for value in (" a", "a b", "a. b", ".a.b", "a /b".replace(" ", "_")):
            with self.subTest(accepted=value):
                self.assertEqual(safe_path(value), value)

    def test_the_device_name_rule_looks_at_the_text_before_the_first_dot_of_every_component(self) -> None:
        for value in ("CON", "con", "Con.txt", "a/PRN", "AUX.tar.gz", "d/NUL/x", "COM1", "lpt9.dat", "COM0", "LPT0.x", "COM¹", "LPT².t", "x/com³/y"):
            with self.subTest(value=value):
                refuses(self, lambda v=value: safe_path(v), "Nonportable path")
        for value in ("CONX", "xCON", "COM10", "COM", "NU", "a.CON", "dir.con/x", "console", "COM⁴", "LPT⁰"):
            with self.subTest(accepted=value):
                self.assertEqual(safe_path(value), value)


# ---------------------------------------------------------------- unique_paths
class UniquePathsTests(unittest.TestCase):
    def test_distinct_paths_pass(self) -> None:
        for names in ([], ["a"], ["a", "b"], ["a/b", "a/c"], ["ab", "a"], ["a/b", "ab"], ["x/y/z", "x/y/w", "x/v"], ["a", "a.b"], ["a-b", "a_b"]):
            with self.subTest(names=names):
                unique_paths(names)

    def test_duplicates_and_case_collisions_are_refused(self) -> None:
        for names in (["a", "a"], ["a", "A"], ["a/b", "A/B"], ["A/b", "a/B"], ["x", "y", "x"], ["Straße", "STRASSE"], ["ß", "SS"], ["ß", "ss"]):
            with self.subTest(names=names):
                refuses(self, lambda n=names: unique_paths(n), "Duplicate or case-colliding")

    def test_canonically_equivalent_unicode_names_collide(self) -> None:
        for names in (["é", "é"], ["é", "é"], ["a/é", "a/é"], ["İ", "i̇"], ["Å", "Å"]):
            with self.subTest(names=[ascii(n) for n in names]):
                refuses(self, lambda n=names: unique_paths(n), "Duplicate or case-colliding")

    def test_a_file_may_not_be_a_directory_of_another_member(self) -> None:
        for names in (["a", "a/b"], ["a/b", "a"], ["a/b/c", "a/b"], ["a/b", "a/b/c"], ["x", "a/b", "a/b/c/d"], ["A", "a/b"], ["a", "A/b"]):
            with self.subTest(names=names):
                refuses(self, lambda n=names: unique_paths(n), "(File/directory|Duplicate)")

    def test_each_name_must_itself_be_a_safe_path(self) -> None:
        for names in (["a", "../b"], ["a", ""], ["a", "b."], ["CON", "a"], ["a", "b\\c"], [5, "a"], ["a", None]):
            with self.subTest(names=names):
                refuses(self, lambda n=names: unique_paths(n), "(Unsafe|Nonportable)")

    def test_a_prefix_that_is_not_a_path_prefix_is_not_a_collision(self) -> None:
        unique_paths(["a", "ab/c", "a b/c", "a.b/c"])


# ---------------------------------------------------------------- validate_header
def header(profile: str = "compiled") -> dict:
    common = {"source": {"repository": "x/y", "commit": COMMIT}, "standards": {}, "evidence": {}}
    if profile == "poc":
        return {"schemaVersion": 1, "packageType": "experiment-compiler-qualification-candidate", "status": "qualification-candidate", **common}
    if profile == "compiled":
        return {"schemaVersion": 1, "packageType": "compiled-experiment", "profile": "compiled-experiment-v1", "status": "reproducible", **common}
    return {"schemaVersion": 2, "packageType": "compiled-experiment", "profile": "compiled-experiment-lifecycle-v1", **common}


PROFILES = {"poc": "poc-v1", "compiled": "compiled-experiment-v1", "lifecycle": "compiled-experiment-lifecycle-v1"}


class ValidateHeaderTests(unittest.TestCase):
    def test_each_profile_is_recognised(self) -> None:
        for key, profile in PROFILES.items():
            self.assertEqual(validate_header(header(key)), profile, key)

    def test_the_header_must_be_an_object_with_exactly_one_of_the_three_key_sets(self) -> None:
        for bad in (None, [], "text", 5, [header()]):
            refuses(self, lambda b=bad: validate_header(b), "unexpected or missing fields", str(bad)[:20])
        for key in PROFILES:
            for field in header(key):
                broken = header(key)
                del broken[field]
                # Removing 'profile' from a compiled header, or 'status' from a compiled one, leaves another profile's key set, which
                # then fails on its values: still a refusal, with a different message.
                collapses = {("compiled", "profile"): "Unsupported poc-v1", ("compiled", "status"): "Unsupported lifecycle manifest schema version"}
                refuses(self, lambda b=broken: validate_header(b), collapses.get((key, field), "unexpected or missing fields"), f"{key} without {field}")
            extra = {**header(key), "extra": 1}
            refuses(self, lambda b=extra: validate_header(b), "unexpected or missing fields", f"{key} with an extra key")
        mixed = {**header("lifecycle"), "status": "reproducible"}  # a lifecycle header plus a status is the compiled key set, at schema version 2
        refuses(self, lambda: validate_header(mixed), "Unsupported manifest schema version")

    def test_schema_versions_are_exact_integers(self) -> None:
        for key, good, other in (("poc", 1, 2), ("compiled", 1, 2), ("lifecycle", 2, 1)):
            for bad in (0, other, 3, True, 1.0, "1", None, -1):
                if bad == good and type(bad) is int:
                    continue
                broken = {**header(key), "schemaVersion": bad}
                refuses(self, lambda b=broken: validate_header(b), "schema version", f"{key} schemaVersion={bad!r}")

    def test_poc_and_compiled_profiles_pin_package_type_status_and_profile(self) -> None:
        for field, value in (("packageType", "other"), ("packageType", ""), ("status", "other"), ("status", "reproducible")):
            broken = {**header("poc"), field: value}
            refuses(self, lambda b=broken: validate_header(b), "Unsupported poc-v1", f"poc {field}={value!r}")
        for field, value in (("packageType", "other"), ("status", "qualification-candidate"), ("status", ""), ("profile", "compiled-experiment-lifecycle-v1"),
                             ("profile", "poc-v1"), ("profile", None)):
            broken = {**header("compiled"), field: value}
            refuses(self, lambda b=broken: validate_header(b), "Unsupported compiled experiment", f"compiled {field}={value!r}")

    def test_lifecycle_profile_pins_package_type_and_profile(self) -> None:
        for field, value in (("packageType", "other"), ("packageType", "experiment-compiler-qualification-candidate"), ("profile", "compiled-experiment-v1"), ("profile", "")):
            broken = {**header("lifecycle"), field: value}
            refuses(self, lambda b=broken: validate_header(b), "Unsupported lifecycle Compiled Experiment", f"lifecycle {field}={value!r}")

    def test_the_source_must_name_a_repository_and_a_full_lowercase_commit(self) -> None:
        for key in PROFILES:
            bad_sources = [
                None, [], "x/y", {}, {"repository": "x/y"}, {"commit": COMMIT}, {"repository": "x/y", "commit": COMMIT, "extra": 1},
                {"repository": "", "commit": COMMIT}, {"repository": 5, "commit": COMMIT}, {"repository": None, "commit": COMMIT},
                {"repository": "x/y", "commit": "1" * 39}, {"repository": "x/y", "commit": "1" * 41}, {"repository": "x/y", "commit": "A" * 40},
                {"repository": "x/y", "commit": "g" * 40}, {"repository": "x/y", "commit": ""}, {"repository": "x/y", "commit": 5},
                {"repository": "x/y", "commit": None}, {"repository": "x/y", "commit": COMMIT + "\n"},
            ]
            for source in bad_sources:
                broken = {**header(key), "source": source}
                refuses(self, lambda b=broken: validate_header(b), "Source must declare", f"{key} source={source!r}")

    def test_standards_and_evidence_must_be_objects(self) -> None:
        for key in PROFILES:
            for field in ("standards", "evidence"):
                for bad in (None, [], "x", 5, True):
                    broken = {**header(key), field: bad}
                    refuses(self, lambda b=broken: validate_header(b), "must be JSON objects", f"{key} {field}={bad!r}")
                filled = {**header(key), field: {"k": [1, {"z": None}]}}
                self.assertEqual(validate_header(filled), PROFILES[key])

    def test_checks_run_in_the_documented_order(self) -> None:
        both = {**header("compiled"), "schemaVersion": 9, "packageType": "other"}
        refuses(self, lambda: validate_header(both), "schema version")  # the version is checked before the profile fields
        both = {**header("compiled"), "packageType": "other", "source": None}
        refuses(self, lambda: validate_header(both), "Unsupported compiled experiment")  # ... and those before the source


# ---------------------------------------------------------------- _verification_basis
class VerificationBasisTests(unittest.TestCase):
    def test_without_any_reference_the_basis_is_internal_consistency(self) -> None:
        self.assertEqual(_verification_basis(SHA, 5, None, None), "internal-consistency")

    def test_a_recipe_alone_is_a_reviewed_recipe(self) -> None:
        for recipe in ({"id": "x"}, {"expectedPackage": None}, {"expectedPackage": {"manifestSha256": SHA}}):
            self.assertEqual(_verification_basis(SHA, 5, None, recipe), "reviewed-recipe", str(recipe))
        self.assertEqual(_verification_basis(SHA, 5, None, {}), "internal-consistency", "an empty recipe is no recipe")

    def test_a_matching_complete_pin_gives_the_strongest_basis(self) -> None:
        pin = {"expectedPackage": {"sha256": SHA, "size": 5}}
        self.assertEqual(_verification_basis(SHA, 5, None, pin), "complete-package-sha256")
        self.assertEqual(_verification_basis(SHA, 5, SHA, None), "complete-package-sha256")
        self.assertEqual(_verification_basis(SHA, 5, SHA, pin), "complete-package-sha256")
        self.assertEqual(_verification_basis(SHA, 5, SHA, {}), "complete-package-sha256")
        self.assertEqual(_verification_basis(SHA, 5, None, {"expectedPackage": {"sha256": SHA, "size": 5, "manifestSha256": OTHER}}), "complete-package-sha256")

    def test_an_argument_pin_must_be_a_matching_digest(self) -> None:
        for expected in (OTHER, "zz", "", "A" * 64, SHA.upper(), "a" * 63, 5):
            refuses(self, lambda e=expected: _verification_basis(SHA, 5, e, None), "Package SHA-256 mismatch", repr(expected))

    def test_a_recipe_pin_must_match_both_hash_and_size(self) -> None:
        for pin in ({"sha256": OTHER, "size": 5}, {"sha256": SHA, "size": 6}, {"sha256": SHA, "size": 4}, {"sha256": OTHER, "size": 6}):
            refuses(self, lambda p=pin: _verification_basis(SHA, 5, None, {"expectedPackage": p}), "differs from recipe compatibility target", str(pin))

    def test_the_argument_is_checked_before_the_recipe(self) -> None:
        pin = {"expectedPackage": {"sha256": OTHER, "size": 5}}
        refuses(self, lambda: _verification_basis(SHA, 5, OTHER, pin), "Package SHA-256 mismatch")
        refuses(self, lambda: _verification_basis(SHA, 5, SHA, pin), "differs from recipe compatibility target")


# ---------------------------------------------------------------- _validate_zip_inventory
def info(name: str = "a", *, flag_bits: int = 0, mode: int | None = 0o100644, compress_type: int = zipfile.ZIP_DEFLATED) -> zipfile.ZipInfo:
    item = zipfile.ZipInfo(name)
    item.flag_bits = flag_bits
    item.external_attr = 0 if mode is None else mode << 16
    item.compress_type = compress_type
    return item


class ValidateZipInventoryTests(unittest.TestCase):
    def test_at_least_two_members_are_required(self) -> None:
        refuses(self, lambda: _validate_zip_inventory([]), "Invalid ZIP member count")
        refuses(self, lambda: _validate_zip_inventory([info("a")]), "Invalid ZIP member count")
        _validate_zip_inventory([info("a"), info("b")])

    def test_regular_files_with_supported_compression_are_accepted(self) -> None:
        for mode in (0o100644, 0o100755, 0o100000, None, 0o644, 0):
            for compress in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                with self.subTest(mode=mode, compress=compress):
                    _validate_zip_inventory([info("a", mode=mode, compress_type=compress), info("b")])

    def test_each_unsupported_member_property_is_refused_on_either_member(self) -> None:
        cases = {
            "encrypted": dict(flag_bits=1), "encrypted with other flags": dict(flag_bits=0x809), "symlink": dict(mode=stat.S_IFLNK | 0o777),
            "directory mode": dict(mode=stat.S_IFDIR | 0o755), "character device": dict(mode=stat.S_IFCHR | 0o600), "fifo": dict(mode=stat.S_IFIFO | 0o600),
            "socket": dict(mode=stat.S_IFSOCK | 0o600), "bzip2": dict(compress_type=zipfile.ZIP_BZIP2), "lzma": dict(compress_type=zipfile.ZIP_LZMA),
        }
        for label, properties in cases.items():
            for position in (0, 1):
                members = [info("a"), info("b")]
                members[position] = info("ab"[position], **properties)
                with self.subTest(case=label, position=position):
                    refuses(self, lambda m=members: _validate_zip_inventory(m), "Unsupported ZIP member")

    def test_a_flag_bit_other_than_encryption_is_not_an_error_by_itself(self) -> None:
        _validate_zip_inventory([info("a", flag_bits=0x800), info("b", flag_bits=0x08)])  # UTF-8 names, data descriptor

    def test_names_must_be_safe_and_unique(self) -> None:
        refuses(self, lambda: _validate_zip_inventory([info("a"), info("A")]), "Duplicate or case-colliding")
        refuses(self, lambda: _validate_zip_inventory([info("a"), info("a")]), "Duplicate or case-colliding")
        refuses(self, lambda: _validate_zip_inventory([info("a"), info("../b")]), "Unsafe")
        refuses(self, lambda: _validate_zip_inventory([info("a"), info("CON")]), "Nonportable")
        refuses(self, lambda: _validate_zip_inventory([info("a"), info("a/b")]), "File/directory")
        refuses(self, lambda: _validate_zip_inventory([info("a"), info("dir/")]), "Unsafe")

    def test_a_name_that_the_zip_library_rewrote_is_refused(self) -> None:
        rewritten = info("b")
        rewritten.filename = "c"  # the library's view differs from the name stored in the archive
        refuses(self, lambda: _validate_zip_inventory([info("a"), rewritten]), "Unsupported ZIP member")


# ---------------------------------------------------------------- _manifest_inventory
def member(path: str, sha: str = SHA, size: int = 3) -> dict:
    return {"path": path, "sha256": sha, "size": size}


def manifest(*members: dict, profile: str = "compiled") -> dict:
    return {**header(profile), "members": list(members)}


class ManifestInventoryTests(unittest.TestCase):
    NAMES = {core.MANIFEST, "a", "b/c"}

    def test_a_consistent_inventory_returns_the_profile_and_the_members(self) -> None:
        for key, profile in PROFILES.items():
            members = [member("a"), member("b/c", OTHER, 0)]
            self.assertEqual(_manifest_inventory(manifest(*members, profile=key), self.NAMES), (profile, members))

    def test_the_manifest_must_be_an_object_with_members(self) -> None:
        for bad in (None, [], "x", 5):
            refuses(self, lambda b=bad: _manifest_inventory(b, self.NAMES), "Missing manifest member inventory")
        refuses(self, lambda: _manifest_inventory(header(), self.NAMES), "Missing manifest member inventory")

    def test_the_header_is_validated_without_the_members_key(self) -> None:
        broken = manifest(member("a"), member("b/c"))
        broken["schemaVersion"] = 9
        refuses(self, lambda: _manifest_inventory(broken, self.NAMES), "schema version")
        extra = {**manifest(member("a"), member("b/c")), "unexpected": 1}
        refuses(self, lambda: _manifest_inventory(extra, self.NAMES), "unexpected or missing fields")

    def test_the_member_list_must_be_a_nonempty_list(self) -> None:
        for bad in (None, {}, "a", 5, [], ()):
            broken = {**header(), "members": bad}
            refuses(self, lambda b=broken: _manifest_inventory(b, {core.MANIFEST}), "member list must be nonempty")

    def test_each_member_needs_exactly_a_path_a_digest_and_a_size(self) -> None:
        bad_members = [
            None, "a", [], {}, {"path": "a"}, {"path": "a", "sha256": SHA}, {"path": "a", "size": 3}, {"sha256": SHA, "size": 3},
            {**member("a"), "extra": 1}, member("a", "A" * 64), member("a", "a" * 63), member("a", "g" * 64), member("a", 5), member("a", None),
            member("a", SHA, -1), member("a", SHA, True), member("a", SHA, "3"), member("a", SHA, 3.0), member("a", SHA, None),
        ]
        for item in bad_members:
            broken = manifest(item, member("b/c"))
            refuses(self, lambda b=broken: _manifest_inventory(b, self.NAMES), "Malformed manifest member", repr(item))
        self.assertEqual(_manifest_inventory(manifest(member("a", SHA, 0), member("b/c")), self.NAMES)[0], "compiled-experiment-v1")  # size 0 is legal

    def test_the_inventory_must_match_the_archive_exactly(self) -> None:
        full = manifest(member("a"), member("b/c"))
        for names in ({core.MANIFEST, "a"}, {"a", "b/c"}, {core.MANIFEST, "a", "b/c", "extra"}, {core.MANIFEST, "a", "x"}, set()):
            refuses(self, lambda n=names: _manifest_inventory(full, n), "ZIP inventory differs from manifest", str(sorted(names)))

    def test_declared_paths_must_be_unique_safe_and_may_not_shadow_the_manifest(self) -> None:
        refuses(self, lambda: _manifest_inventory(manifest(member("a"), member("a")), {core.MANIFEST, "a"}), "Duplicate or case-colliding")
        refuses(self, lambda: _manifest_inventory(manifest(member("a"), member("A")), {core.MANIFEST, "a", "A"}), "Duplicate or case-colliding")
        refuses(self, lambda: _manifest_inventory(manifest(member(core.MANIFEST)), {core.MANIFEST}), "Duplicate or case-colliding")
        refuses(self, lambda: _manifest_inventory(manifest(member("../a")), {core.MANIFEST, "../a"}), "Unsafe")
        refuses(self, lambda: _manifest_inventory(manifest(member("a"), member("a/b")), {core.MANIFEST, "a", "a/b"}), "File/directory")


if __name__ == "__main__":
    unittest.main()
