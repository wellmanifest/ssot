# SPDX-License-Identifier: Apache-2.0
"""Conformance and live read-only invocation tests for operations/dockuri.json."""

from __future__ import annotations

import importlib
import inspect
import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT / "src"
MANIFEST_PATH = ROOT / "operations" / "dockuri.json"
SECRET_PATTERN = re.compile(
    r"(?:"
    + "gh"
    + r"p_|"
    + "github_"
    + r"pat_|"
    + "sk"
    + r"-[A-Za-z0-9_-]{12,}|"
    + "AK"
    + r"IA[0-9A-Z]{16}|"
    + "PRIV"
    + r"ATE KEY|"
    + r"bearer\s+[A-Za-z0-9._-]{16,})",
    re.IGNORECASE,
)


def _load_strict(path: Path) -> dict:
    def unique_object(pairs: list[tuple[str, object]]) -> dict:
        result: dict = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON key: {key}")
            result[key] = value
        return result

    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_object)


def _matches_type(value: object, expected: str) -> bool:
    if expected == "object":
        return isinstance(value, dict)
    if expected == "array":
        return isinstance(value, list)
    if expected == "string":
        return isinstance(value, str)
    if expected == "boolean":
        return type(value) is bool
    if expected == "integer":
        return type(value) is int
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "null":
        return value is None
    raise AssertionError(f"unsupported JSON type: {expected!r}")


def _assert_matches_schema(value: object, schema: dict, path: str = "$") -> None:
    if "const" in schema and (type(value) is not type(schema["const"]) or value != schema["const"]):
        raise AssertionError(f"{path}: expected const {schema['const']!r}, got {value!r}")
    expected_type = schema.get("type")
    if expected_type is not None:
        allowed = expected_type if isinstance(expected_type, list) else [expected_type]
        if not any(_matches_type(value, item) for item in allowed):
            raise AssertionError(f"{path}: expected type {allowed!r}, got {type(value).__name__}")
    if isinstance(value, dict):
        properties = schema.get("properties", {})
        for req_key in schema.get("required", []):
            if req_key not in value:
                raise AssertionError(f"{path}: missing required key {req_key!r}")
        if schema.get("additionalProperties") is False:
            extras = sorted(set(value) - set(properties))
            if extras:
                raise AssertionError(f"{path}: unexpected extra keys {extras!r}")
        for key, prop_schema in properties.items():
            if key in value:
                _assert_matches_schema(value[key], prop_schema, f"{path}.{key}")
    elif isinstance(value, list):
        min_items = schema.get("minItems")
        if min_items is not None and len(value) < min_items:
            raise AssertionError(f"{path}: expected at least {min_items} items, got {len(value)}")
        item_schema = schema.get("items")
        if isinstance(item_schema, dict):
            for idx, item in enumerate(value):
                _assert_matches_schema(item, item_schema, f"{path}[{idx}]")
    elif isinstance(value, str):
        min_length = schema.get("minLength")
        if min_length is not None and len(value) < min_length:
            raise AssertionError(f"{path}: expected minLength {min_length}, got {len(value)}")


class SsotDockuriManifestTests(unittest.TestCase):
    def test_manifest_is_closed_read_only_and_secret_free(self) -> None:
        raw_text = MANIFEST_PATH.read_text(encoding="utf-8")
        self.assertIsNone(SECRET_PATTERN.search(raw_text))

        manifest = _load_strict(MANIFEST_PATH)
        self.assertEqual(manifest["schema"], "wellmanifest.dockuri/manifest/v1")
        self.assertEqual(manifest["app"], "wellmanifest-ssot")
        self.assertEqual(manifest["repository"], "https://github.com/wellmanifest/ssot")
        self.assertEqual(manifest["authority"], "catalog_only_no_execution_grant")
        self.assertIs(manifest["grants_execution_authority"], False)

        ops = manifest["operations"]
        self.assertEqual(len(ops), 5)
        self.assertEqual(len({op["id"] for op in ops}), 5)
        self.assertEqual(len({op["uri"] for op in ops}), 5)

        for op in ops:
            self.assertTrue(op["uri"].startswith("proc://wellmanifest-ssot/"))
            self.assertTrue(op["uri"].endswith("/v1"))
            self.assertTrue(op["effects"])
            self.assertTrue(set(op["effects"]).issubset({"pure", "read"}))
            self.assertEqual(op["inputSchema"]["type"], "object")
            self.assertIs(op["inputSchema"]["additionalProperties"], False)

            output_schema = op.get("outputSchema")
            self.assertIsInstance(output_schema, dict)
            self.assertTrue(output_schema)
            if output_schema.get("type") == "object":
                self.assertIs(output_schema.get("additionalProperties"), False)
                self.assertIsInstance(output_schema.get("properties"), dict)
            elif output_schema.get("type") == "array":
                items = output_schema.get("items")
                self.assertIsInstance(items, dict)
                self.assertEqual(items.get("type"), "object")
                self.assertIs(items.get("additionalProperties"), False)
            else:
                self.fail(f"{op['id']}: unexpected outputSchema type {output_schema.get('type')!r}")

    def test_all_five_runtime_refs_resolve_match_signatures_and_invoke(self) -> None:
        if str(SRC_DIR) not in sys.path:
            sys.path.insert(0, str(SRC_DIR))
        manifest = _load_strict(MANIFEST_PATH)
        resolved: dict[str, object] = {}
        schemas: dict[str, dict] = {}
        for op in manifest["operations"]:
            rel_path, symbol = op["runtimeRef"].split(":", 1)
            self.assertTrue(rel_path.startswith("src/"), rel_path)
            mod_name = rel_path.removeprefix("src/").removesuffix(".py")
            module = importlib.import_module(mod_name)
            target = getattr(module, symbol, None)
            self.assertTrue(callable(target), f"{op['runtimeRef']} is not callable")
            params = set(inspect.signature(target).parameters)
            self.assertTrue(set(op["inputSchema"]["required"]).issubset(params))
            self.assertTrue(set(op["inputSchema"]["properties"]).issubset(params))
            resolved[op["id"]] = target
            schemas[op["id"]] = op["outputSchema"]

        questionnaire = resolved["ssot_load_questionnaire"]()
        self.assertIsInstance(questionnaire, dict)
        _assert_matches_schema(questionnaire, schemas["ssot_load_questionnaire"])

        answers = _load_strict(ROOT / "examples" / "c2004-backend-shared-py.interview.json")
        interview_ok = [f.as_dict() for f in resolved["ssot_validate_interview"](answers)]
        self.assertEqual(interview_ok, [])
        _assert_matches_schema(interview_ok, schemas["ssot_validate_interview"])
        interview_bad = [f.as_dict() for f in resolved["ssot_validate_interview"]({})]
        self.assertTrue(interview_bad)
        _assert_matches_schema(interview_bad, schemas["ssot_validate_interview"])

        decision = resolved["ssot_classify"](answers)
        _assert_matches_schema(decision, schemas["ssot_classify"])

        decision_ok = [f.as_dict() for f in resolved["ssot_validate_decision"](decision)]
        self.assertEqual(decision_ok, [])
        _assert_matches_schema(decision_ok, schemas["ssot_validate_decision"])
        decision_bad = [f.as_dict() for f in resolved["ssot_validate_decision"]({})]
        self.assertTrue(decision_bad)
        _assert_matches_schema(decision_bad, schemas["ssot_validate_decision"])

        lock_doc = _load_strict(ROOT / "examples" / "standards-lock.adopter.json")
        lock_ok = [f.as_dict() for f in resolved["ssot_validate_standards_lock"](lock_doc)]
        self.assertEqual(lock_ok, [])
        _assert_matches_schema(lock_ok, schemas["ssot_validate_standards_lock"])
        lock_bad = [f.as_dict() for f in resolved["ssot_validate_standards_lock"]({})]
        self.assertTrue(lock_bad)
        _assert_matches_schema(lock_bad, schemas["ssot_validate_standards_lock"])

    def test_schema_validator_rejects_extra_keys_and_bad_findings(self) -> None:
        finding_list_schema = {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["code", "path", "message"],
                "properties": {
                    "code": {"type": "string", "minLength": 1},
                    "path": {"type": "string", "minLength": 1},
                    "message": {"type": "string", "minLength": 1},
                },
            },
        }
        with self.assertRaises(AssertionError):
            _assert_matches_schema([{"code": "X", "path": "$", "message": "m", "extra": 1}], finding_list_schema)
        with self.assertRaises(AssertionError):
            _assert_matches_schema([{"code": "", "path": "$", "message": "m"}], finding_list_schema)


if __name__ == "__main__":
    unittest.main()
