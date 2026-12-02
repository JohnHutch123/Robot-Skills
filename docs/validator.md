# RS reader, writer and authoring validator

The Python package reads and writes RS sources in all three forms (`.rsk` text,
YAML and JSON) and validates them against the **`rs-authoring-v2`** profile,
which accepts `rs 0.1` sources and draft `rs 0.2` sources, skills and robot
profiles. It follows the [v0.2 working draft](../spec/rs-spec-v0.2.md), not a
ratified standard, and gives no permission to run a robot. It does not execute
plans, resolve dependencies, verify signatures or certify motion accuracy.

Robot safety remains the robot manufacturer's responsibility, as defined in the
specification's [safety scope](../spec/rs-spec-v0.2.md#safety-scope-and-manufacturer-responsibility).
Validator success does not replace manufacturer safety controls or authorize
execution.

## Install and run

Use Python 3.11 or later. From the repository root, in PowerShell:

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\python.exe -m robot_skills tests\fixtures\position-cup.yaml
.\.venv\Scripts\python.exe -m robot_skills --json --warnings-as-errors tests\fixtures\position-cup.yaml
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Installing also provides `rs-validate` in the environment's `Scripts` directory.
The package has two runtime dependencies: PyYAML and jsonschema. Reinstall after
source changes, or use `pip install -e .` for development.

The CLI accepts one or more `.rsk`, `.yaml`, `.yml` or `.json` files. Exit codes are `0`
for a successful check, `1` for invalid/unreadable input (or warnings with
`--warnings-as-errors`), and `2` for invalid CLI usage. Invalid files do not
prevent the remaining files from being checked.

To convert one valid file to another form, add `--emit rsk`, `--emit yaml` or
`--emit json`; the converted source is printed to stdout:

```powershell
.\.venv\Scripts\python.exe -m robot_skills --emit yaml examples\skills\unscrew-cap.rsk
```

The fixtures use synthetic zero weights and a public test key (the RFC 8032
test key). They demonstrate format validity only; they are not recorded
trajectories or signed skills. The bottle example deliberately retains
placeholder keys and weights and **fails** validation. Its `bottle.cap.rim` also
needs an explicit part declaration. `.rsp` packets and learning records are
rejected, not silently parsed.

## What is checked

The packaged [JSON Schema](../src/robot_skills/skill.schema.json) uses Draft
2020-12. It checks required fields, field types, unknown fields, UUID v7 syntax,
SemVer syntax, class/tag syntax, provenance, source tree shapes and the action
vocabulary. Structural failures are reported before semantic checks.

Semantic checks cover:

- Explicit object/part paths in actions, conditions and motion frames; named
  motion and data references; duplicate or unknown starter capabilities.
- Positive durations, minimum physical limits with compatible units, angular
  versus linear `by` quantities, and force caps.
- Condition syntax and argument counts, declared object references, date
  ordering, parent identity and simulator pass counts.
- Strict base64, numeric storage ranges, finite numeric values, declared data
  counts and DMP `dims * basis` weight counts.

The validator does not infer a type's parts or capabilities. Declare a nested
part as `{type: CrownCap, parts: {rim: Edge}}`; a leaf part can simply be `Edge`.
Unknown fields outside `ext` are errors. Optional `ext: {vendor: {...}}` content
is preserved with an `extension.unchecked` warning, not treated as understood.
A skill that depends on an extension lists it in `requires_ext`; this
validator then refuses it, as the specification requires of any reader that
does not understand the extension.

An omitted `abort` produces a warning. Every `use` produces a
`dependency.unresolved` warning even if it supplies an ID; there is no catalogue
resolver or check of a callee's requirements. Use `--warnings-as-errors` when
unchecked dependencies or extensions must prevent a successful CLI result.

### Deliberately bounded syntax

This profile makes the following source conventions explicit without claiming
to settle the eventual execution or binary standards:

| Area | Supported form |
| --- | --- |
| Source version | `rs: "0.1"` or `rs: "0.2"`; `.rsk` files start with `rs 0.1` or `rs 0.2` |
| Text form | The [grammar](../spec/rs-spec-v0.2.md#grammar-rules) of the v0.2 draft, for skills and robot profiles; one skill or robot per file |
| Equivalence | `.rsk`, YAML and JSON read to one data model; `normalize()` gives conditions one canonical spelling so models from different forms compare equal |
| Conditions | `not`, `and`, `or`, grouping; precedence is `not`, then `and`, then `or` |
| Predicates | The 16 predicates of the packaged [predicate registry](../src/robot_skills/vocabulary/predicates.yaml), with argument kinds object reference, CamelCase type or `left`/`right` hand. Any other predicate is an error |
| Object types | Types of declared objects and parts, and in `is`/`contains`, are looked up in the [object type registry](../src/robot_skills/vocabulary/object-types.yaml); an unknown type is a `type.unknown` warning |
| Time limits | `within: <duration>` on any action or `use`, in `s` or `ms` |
| Parallel branches | Two branches of one `parallel` must not name the same hand (`with:` or `hand:` anywhere inside them); otherwise `parallel.resource` |
| Measurements | `force <comparison> number N` and `torque <comparison> number Nm`; comparisons are `<`, `<=`, `>`, `>=`, `==`, `!=` |
| Controls | `sequence`, `fallback`, `parallel`: nonempty node lists; `retry`, `repeat`: `{times: positive integer, do: [nodes]}` |
| Selection | `select: {branches: [{when: condition, do: node}], else: node}`; `else` is optional |
| Actions | One verb per node; object actions use `{what: object, ...}`; `say` takes a string, `wait` takes a duration |
| Action options | `to`, `about`, `in`: object references; `with`: `left/right`; `motion`: name; `force`: `<= quantity N`; `torque`: `<= quantity Nm`; `by`: `deg/rad` for `rotate/orient`, otherwise `m/mm`; `expect`: `force ~ quantity N` or `torque ~ quantity Nm`, not above the cap; `fail_on: {limit: reason, slip: reason}`, where `limit` needs a cap |
| Reasonable Human caps | `force`/`torque` may be `<= rh.<action>.<level>` with level `weak` or `reasonable`; `twist` needs `rh.twist(d: <mm or m>).<level>`, 20 to 110 mm. The skill must list `profiles: [{name: rs-rh, version: range}]`. Values match [`profiles/rs-rh.yaml`](../profiles/rs-rh.yaml) 1.0 |
| Failure reasons | `failures: [names]` lists the reasons a skill can fail with; every `fail_on` reason must be listed |
| Calls (rs 0.2) | `uses: {name: {id: UUID, version: range}}` lists every called skill once; `use: {skill: name, target: optional object, hand: optional left/right, on_fail: [{reason: name, do: node}]}` calls it. A call to a name missing from `uses` is an error, an unused entry a warning |
| Calls (rs 0.1) | `use: {skill: name, version: range, id: optional UUID, target, hand, on_fail}`; `uses` is not allowed |
| Ranges | Space-separated terms that must all hold: `>=1.0 <2.0`, `=1.2.3`, `^1.2`; unsigned `major.minor` or `major.minor.patch`, no leading zeros; no OR, wildcard or `latest`. Prereleases never satisfy a range yet |
| Required extensions (rs 0.2) | `requires_ext: [vendor]`; each needs an `ext` block. This validator understands no extensions, so it reports `extension.unsupported` and refuses such a skill |
| Robot profiles | `robot`, semantic `version` (rs 0.2), `body: {urdf or mjcf: file}`, `has: [capabilities]`, `limits` in `kg`, `m`/`mm` and `N`, `actions: all` or a list of verbs, optional `ext` |
| Motions | `dmp` (`frame`, `dims` 6 or 7, `basis`, `duration`, `weights`), `promp` (`mean` and `spread` instead of `weights`), `spline` (`frame`, `dims`, `duration`, `points`) and `force` (`frame`, `duration`, `points`). Counts must match `dims × basis`; spline and force points must be f32 and are checked by the [reference evaluator](../src/robot_skills/motion.py) for timing and unit quaternions |
| Data | `type: f16/f32/i16`, positive `count`, exactly one of `values: [numbers]` or `b64: string` |
| Binary numeric source blocks | IEEE binary16/binary32 or signed int16, little-endian for this authoring profile only |
| Provenance | ISO date strings, `origin: written/recorded/learned`, hexadecimal 32-byte `ed25519:` public key, licence; optional `parent`, `robot`, `region`, `tested` |

Other action-specific contracts (for example whether `position` requires `to`)
remain unspecified. Accepted action shapes do not establish that the action
is meaningful or implementable. `is` checks argument syntax, not membership
in an agreed object ontology. Unknown predicates, models and detailed recording-origin
blocks are rejected rather than given incomplete success-shaped validation.

`python -m robot_skills.motion skill.rsk <motion>` samples one motion at 100 Hz
and prints CSV, for plotting or for a viewer. The golden files in
[`tests/golden/`](../tests/golden/) are the conformance tests for any other
motion implementation, such as a Delphi one.

`python -m robot_skills.match robot.rsk skill.rsk --library examples/skills`
(installed as `rs-match`) runs the catalogue match: it reports `match`,
`partial`, `unchecked` or `no-match`, names each missing capability or limit,
and lists every `select` and `fallback` branch. `--json` gives a structured
result. It exits 0 when at least one complete path works on the robot. The
runtime check, `robot_skills.match.preflight(skill, body)`, takes any
`robot_skills.body.Body`, including `CBody` for an adapter in a shared library.

Input is a single UTF-8 document (files may have a BOM), limited to 1 MiB,
64 container levels and 50,000 values. YAML aliases, merge keys, explicit tags,
duplicate keys, non-string mapping keys and non-JSON values are rejected.
Implicit YAML dates remain strings; only lowercase `true`/`false` and
JSON-style numbers are implicitly typed. JSON also rejects duplicate keys
and non-finite numbers. Numeric type compatibility is checked, but f16/f32
rounding is not a proof of trajectory accuracy.

## Python read/write API

The validation library is independent of the CLI. Its data model is ordinary
JSON-compatible dictionaries, lists and scalar values:

```python
from pathlib import Path
from robot_skills import read_document, validate_document, write_document

source = Path("tests") / "fixtures" / "position-cup.yaml"
document = read_document(source.read_text(encoding="utf-8"), "yaml")
result = validate_document(document)
if not result.valid:
    raise ValueError(result.to_dict())
json_source = write_document(document, "json")
```

`read_document` checks source syntax and resource limits, not skill semantics.
`validate_document`, `validate_text` and `validate_file` return a
`ValidationResult`; invalid skill input is reported as diagnostics rather than
a Python traceback. `read_document` and `write_document` raise `DocumentError`
with a `diagnostic` attribute on invalid input. `write_document` validates before
serializing, does not mutate the input and returns text rather than writing
files. JSON/YAML semantic read/write round trips are supported; comments,
formatting, COSE envelopes and signatures are not preserved. None of these
functions downloads resources or runs skill actions.

### Delphi and a future C interface

The immediate language-neutral boundary is UTF-8 source plus JSON diagnostics:
Delphi can launch `rs-validate --json file.yaml`, inspect its exit code and parse
stdout. A JSON-mode result has the following envelope:

```json
{
  "api_version": 1,
  "profile": "rs-authoring-v2",
  "passed": true,
  "results": [
    {
      "file": "skill.yaml",
      "profile": "rs-authoring-v2",
      "valid": true,
      "diagnostics": []
    }
  ]
}
```

Each diagnostic has `severity`, `code`, `path`, `message`, `line` and `column`.
Paths are JSON Pointers (an empty path denotes the root). Positions are
1-based where a source parser provides them, otherwise `null`. Schema and
semantic diagnostics use paths, not source line numbers. Diagnostic messages
are for display; integrations should use codes and paths. `valid` means no
errors under this profile; top-level `passed` also accounts for
`--warnings-as-errors`.

A future C ABI can wrap the same library using UTF-8 buffers with explicit
lengths, a returned JSON diagnostic buffer, and an exported free function. It
will need an explicit Python-runtime deployment/embedding strategy and ABI
versioning. No validator DLL or C ABI is implemented yet; it should not
require duplicating the validation rules. (The robot side is different: the
body adapter interface is already a C header,
[`include/rs_body.h`](../include/rs_body.h), with a Delphi unit in
[`bindings/delphi/RS.Body.pas`](../bindings/delphi/RS.Body.pas) whose record
layout the tests check against C with Free Pascal.) The `.rsk` reader in
[`rsk.py`](../src/robot_skills/rsk.py) is a one-token-lookahead recursive-descent
parser, so a native Delphi reader for the viewer can follow it line for line
and be checked against the same fixtures.
