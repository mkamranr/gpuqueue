"""Compare what GPUQueue offers its users with what it promised them.

``tests/compatibility/contract.json`` records the REST API, the SDK, the command line, the
configuration, and the plugin interface. docs/compatibility.md says what may change in them.

    python scripts/contract.py            list incompatible changes; fail if there are any
    python scripts/contract.py --update   record additions; refuses incompatible changes
    python scripts/contract.py --update --new-major-version   record everything
"""

import argparse
import dataclasses
import inspect
import json
import sys
import tempfile
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any, Final

import typer
from pydantic import BaseModel

from gpuqueue import exceptions, plugins, sdk
from gpuqueue.cli.main import app as cli
from gpuqueue.cli.support import ExitCode
from gpuqueue.config import DatabaseConfig, Settings
from gpuqueue.daemon import build_app
from gpuqueue.database import Database
from gpuqueue.hardware.none import NoHardwareProvider
from gpuqueue.sdk import models

RECORDED: Final = Path(__file__).parent.parent / "tests" / "compatibility" / "contract.json"

_INTERNAL: Final = "/api/v1/worker"
"""Between a daemon and its workers, which must run compatible versions."""

Contract = dict[str, Any]


def describe() -> Contract:
    """Describe what this version offers."""
    contract = {
        "api": _describe_api(),
        "configuration": Settings.model_json_schema(),
        "sdk": _describe_module(sdk) | _describe_module(models),
        "plugins": _describe_module(plugins),
        "cli": dict(_describe_commands(typer.main.get_command(cli), "gpuqueue")),
        "exit_codes": {code.name: code.value for code in ExitCode},
        "error_codes": sorted(
            {
                item.code
                for item in vars(exceptions).values()
                if isinstance(item, type) and issubclass(item, exceptions.GPUQueueError)
            }
        ),
    }
    # As it is after being stored.
    result: Contract = json.loads(json.dumps(contract, default=str))
    return result


def _describe_api() -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as directory:
        database = Database(DatabaseConfig(url=f"sqlite:///{directory}/contract.db"))
        try:
            database.migrate()
            app = build_app(Settings(), database, provider=NoHardwareProvider(), api_key=None)
            document = app.openapi()
        finally:
            database.dispose()
    return {
        "paths": {
            path: operations
            for path, operations in document["paths"].items()
            if path != _INTERNAL and not path.startswith(f"{_INTERNAL}/")
        },
        "components": {"schemas": document["components"]["schemas"]},
    }


def _describe_module(module: Any) -> dict[str, Any]:
    names = getattr(module, "__all__", None) or [
        name
        for name, item in vars(module).items()
        if getattr(item, "__module__", None) == module.__name__ and not name.startswith("_")
    ]
    described = {}
    for name in names:
        item = getattr(module, name)
        if isinstance(item, type):
            described[name] = _describe_class(item)
    return described


def _describe_class(kind: type) -> dict[str, Any]:
    members: dict[str, Any] = {}
    if issubclass(kind, BaseModel):
        members |= {name: {"field": True} for name in kind.model_fields}
    elif dataclasses.is_dataclass(kind):
        members["__init__"] = _describe_function(kind)
        members |= {field.name: {"field": True} for field in dataclasses.fields(kind)}
    elif issubclass(kind, str):
        members |= {name: {"value": str(item)} for name, item in kind.__members__.items()}  # type: ignore[attr-defined]
    for name, item in inspect.getmembers(kind):
        own = (getattr(item, "__module__", None) or "").startswith("gpuqueue")
        if inspect.isfunction(item) and own and (name == "__init__" or not name.startswith("_")):
            members.setdefault(name, _describe_function(item))
        elif isinstance(item, property) and not name.startswith("_"):
            members.setdefault(name, {"field": True})
    bases = [base.__name__ for base in kind.__mro__[1:] if base.__module__.startswith("gpuqueue")]
    return {"members": members, "bases": bases}


def _describe_function(function: Any) -> dict[str, Any]:
    parameters = [
        item for name, item in inspect.signature(function).parameters.items() if name != "self"
    ]
    return {
        "positional": [item.name for item in parameters if item.kind is item.POSITIONAL_OR_KEYWORD],
        "parameters": {item.name: item.default is item.empty for item in parameters},
    }


def _describe_commands(command: Any, path: str) -> Iterator[tuple[str, dict[str, Any]]]:
    if hasattr(command, "commands"):
        for name, item in command.commands.items():
            yield from _describe_commands(item, f"{path} {name}")
        return
    arguments = [item for item in command.params if item.param_type_name == "argument"]
    options = [item for item in command.params if item.param_type_name == "option"]
    yield (
        path,
        {
            "positional": [item.name for item in arguments],
            "parameters": {item.name: item.required for item in arguments}
            | {
                name: item.required
                for item in options
                for name in (*item.opts, *item.secondary_opts)
            },
        },
    )


def find_breaks(old: Contract, new: Contract) -> list[str]:
    """Say what worked with ``old`` but may not with ``new``."""
    found = [*_compare_api(old["api"], new["api"])]
    found += _Schemas(old["configuration"], new["configuration"]).compare(
        old["configuration"], new["configuration"], "configuration", sent=True
    )
    for section in ("sdk", "plugins"):
        # A plugin implements the interface, so there an addition matters as well.
        found += _compare_classes(old[section], new[section], section)
    for path, command in old["cli"].items():
        if path not in new["cli"]:
            found.append(f"cli: '{path}' is gone")
        else:
            found += _compare_function(command, new["cli"][path], f"cli: '{path}'")
    for name, value in old["exit_codes"].items():
        if new["exit_codes"].get(name) != value:
            found.append(f"exit code {value} ({name}) has changed")
    found += [
        f"error code {code} is gone"
        for code in old["error_codes"]
        if code not in new["error_codes"]
    ]
    return found


def _compare_api(old: Mapping[str, Any], new: Mapping[str, Any]) -> Iterator[str]:
    schemas = _Schemas(old, new)
    for path, operations in old["paths"].items():
        for method, before in operations.items():
            where = f"{method.upper()} {path}"
            after = new["paths"].get(path, {}).get(method)
            if after is None:
                yield f"{where} is gone"
                continue
            yield from _compare_parameters(schemas, before, after, where)
            body, new_body = before.get("requestBody"), after.get("requestBody")
            if body and new_body:
                yield from schemas.compare(_json(body), _json(new_body), f"{where} body", sent=True)
            if new_body and new_body.get("required") and not (body and body.get("required")):
                yield f"{where} now needs a body"
            for status, response in before["responses"].items():
                if status not in after["responses"]:
                    if status.startswith("2"):
                        yield f"{where} no longer answers with {status}"
                    continue
                yield from schemas.compare(
                    _json(response),
                    _json(after["responses"][status]),
                    f"{where} answer {status}",
                    sent=False,
                )


def _compare_parameters(
    schemas: "_Schemas", before: Mapping[str, Any], after: Mapping[str, Any], where: str
) -> Iterator[str]:
    def index(operation: Mapping[str, Any]) -> dict[tuple[str, str], Any]:
        return {(item["in"], item["name"]): item for item in operation.get("parameters", [])}

    known = index(before)
    for key, item in index(after).items():
        if item.get("required") and not known.get(key, {}).get("required"):
            yield f"{where} now needs the parameter '{key[1]}'"
    for key, item in known.items():
        if key not in index(after):
            yield f"{where} no longer has the parameter '{key[1]}'"
        else:
            yield from schemas.compare(
                item["schema"], index(after)[key]["schema"], f"{where} '{key[1]}'", sent=True
            )


def _json(content: Mapping[str, Any]) -> Any:
    bodies: list[Any] = list(content.get("content", {}).values())
    return bodies[0].get("schema", {}) if bodies else {}


class _Schemas:
    """Compares JSON schemas, each within its own document.

    ``sent`` says who has to understand the values. What users send must stay acceptable. In what
    they receive, nothing may go missing, but there may be more: also more values of an enumeration.
    """

    def __init__(self, old: Mapping[str, Any], new: Mapping[str, Any]) -> None:
        self._old, self._new = old, new
        self._seen: set[tuple[str, str, bool]] = set()

    def compare(self, old: Any, new: Any, where: str, *, sent: bool) -> Iterator[str]:
        names = (old.get("$ref", ""), new.get("$ref", ""), sent)
        if names[0] and names[1]:
            if names in self._seen:
                return
            self._seen.add(names)
        old, new = _resolve(self._old, old), _resolve(self._new, new)
        old_kinds, new_kinds = _alternatives(self._old, old), _alternatives(self._new, new)
        gone, added = old_kinds.keys() - new_kinds.keys(), new_kinds.keys() - old_kinds.keys()
        # A schema without a type accepts anything.
        if sent and gone and "any" not in new_kinds:
            yield f"{where} no longer accepts {', '.join(sorted(gone))}"
        if not sent and added and "any" not in old_kinds:
            yield f"{where} can now be {', '.join(sorted(added))}"
        for kind in sorted(old_kinds.keys() & new_kinds.keys()):
            yield from self._compare_kind(old_kinds[kind], new_kinds[kind], where, sent)

    def _compare_kind(self, old: Any, new: Any, where: str, sent: bool) -> Iterator[str]:
        # Also if received: a value that has gone may have been given another name.
        if "enum" in new and (missing := set(old.get("enum", ["others"])) - {*new["enum"]}):
            verb = "accepts" if sent else "is"
            yield f"{where} no longer {verb} {', '.join(sorted(missing))}"
        if sent:
            for limit, tighter in _LIMITS.items():
                if limit in new and (limit not in old or tighter(old[limit], new[limit])):
                    yield f"{where} is now limited by {limit} {new[limit]}"
            if new.get("pattern") not in (None, old.get("pattern")):
                yield f"{where} must now match {new['pattern']}"
        fields, new_fields = old.get("properties", {}), new.get("properties", {})
        required, now_required = set(old.get("required", [])), set(new.get("required", []))
        for name in sorted(fields.keys() - new_fields.keys()):
            yield f"{where}.{name} is gone"
        if sent:
            yield from (f"{where}.{name} is now needed" for name in sorted(now_required - required))
        else:
            for name in sorted((required - now_required) & new_fields.keys()):
                yield f"{where}.{name} can now be missing"
        for name in fields.keys() & new_fields.keys():
            yield from self.compare(fields[name], new_fields[name], f"{where}.{name}", sent=sent)
        for part in ("items", "additionalProperties"):
            if isinstance(old.get(part), dict) and isinstance(new.get(part), dict):
                yield from self.compare(old[part], new[part], f"{where}[]", sent=sent)


_LIMITS: Final[dict[str, Any]] = {
    **dict.fromkeys(
        ("maximum", "exclusiveMaximum", "maxLength", "maxItems", "maxProperties"),
        lambda old, new: new < old,
    ),
    **dict.fromkeys(
        ("minimum", "exclusiveMinimum", "minLength", "minItems"), lambda old, new: new > old
    ),
}


def _resolve(document: Mapping[str, Any], schema: Any) -> Any:
    while "$ref" in schema:
        target: Any = document
        for part in schema["$ref"].removeprefix("#/").split("/"):
            target = target[part]
        schema = target
    return schema


def _alternatives(document: Mapping[str, Any], schema: Any) -> dict[str, Any]:
    """Return the schema for each type of value that is possible."""
    result: dict[str, Any] = {}
    for item in schema.get("anyOf") or schema.get("oneOf") or [schema]:
        resolved = _resolve(document, item)
        if "anyOf" in resolved:
            result |= _alternatives(document, resolved)
            continue
        kind = resolved.get("type")
        if "const" in resolved:
            resolved = {**resolved, "enum": [resolved["const"]]}
        if kind is None and "enum" in resolved:
            kind = "string"
        result[kind or "any"] = resolved
    return result


def _compare_classes(old: Any, new: Any, where: str) -> Iterator[str]:
    for name, before in old.items():
        after = new.get(name)
        if after is None:
            yield f"{where}: {name} is gone"
            continue
        for base in before["bases"]:
            if base not in after["bases"]:
                yield f"{where}: {name} is no longer a {base}"
        for member, item in before["members"].items():
            now = after["members"].get(member)
            label = f"{where}: {name}.{member}"
            if now is None:
                yield f"{label} is gone"
            elif "parameters" in item and "parameters" in now:
                yield from _compare_function(item, now, label)
            elif item != now:
                yield f"{label} has changed"
        if where == "plugins" and name in _IMPLEMENTED_BY_PLUGINS:
            for member in sorted(after["members"].keys() - before["members"].keys()):
                yield f"{where}: {name} now needs {member}"


_IMPLEMENTED_BY_PLUGINS: Final = frozenset({"HardwareProvider", "Notifier"})


def _compare_function(old: Any, new: Any, where: str) -> Iterator[str]:
    for name in old["parameters"]:
        if name not in new["parameters"]:
            yield f"{where} no longer has '{name}'"
    for name, required in new["parameters"].items():
        if required and not old["parameters"].get(name):
            yield f"{where} now needs '{name}'"
    if new["positional"][: len(old["positional"])] != old["positional"]:
        yield f"{where} takes its arguments in another order"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    parser.add_argument("--update", action="store_true", help="record what is offered now")
    parser.add_argument("--new-major-version", action="store_true", help="allow anything")
    options = parser.parse_args()
    current = describe()
    recorded = json.loads(RECORDED.read_text()) if RECORDED.exists() else current
    breaks = find_breaks(recorded, current)
    for item in breaks:
        print(item)
    if breaks and not options.new_major_version:
        return 1
    if options.update:
        RECORDED.parent.mkdir(exist_ok=True)
        RECORDED.write_text(json.dumps(current, indent=1, sort_keys=True) + "\n")
        print(f"Recorded in {RECORDED}")
    elif not breaks:
        print("Compatible.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
