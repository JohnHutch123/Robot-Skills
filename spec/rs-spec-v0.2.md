# Robot Skills (RS) Specification v0.2 Working Draft

Working draft started 2026-12-02 from [v0.1](rs-spec-v0.1.md). Not yet stable: everything may change. This file is the master copy of the specification; changes are made by pull request.

## Status

RS v0.2 is a working draft, not a stable standard. It keeps v0.1's one skill file with four layers (Contract, Plan, Motion, optional Models) plus Provenance and Signatures. Skills are written in the RS text form (`.rsk`), YAML or JSON; all three read into one data model, which will compile to a signed CBOR packet with a target size of roughly 2 to 16 KB.

**Goal of v0.2:** a complete format that can be parsed, validated, compiled to a signed packet and verified. Running skills in a simulator is planned for v0.3, with MuJoCo as the simulator.

**Done so far:** the complete grammar for skills and robot profiles, the shared data model, version ranges, the `uses` dependency table and required extensions ([Grammar rules](#grammar-rules)); how a plan runs, the predicate list and the object type tree ([Plan layer](#plan-layer)); exact motion maths with a reference evaluator and golden files ([Motion layer](#motion-layer)); two-stage capability matching ([Robot capabilities](#robot-capabilities)) and the ten-call body adapter interface in C and Delphi ([Body adapter](#body-adapter)). A Python [reader, writer and validator](../docs/validator.md) implement them. No packet compiler or plan engine is implemented yet; packet sizes are estimates, not measurements.

Decisions built in: a new grammar with a YAML option; robot capabilities based on RoboEarth's SRDL; action words and class codes based on VDI 2860; class codes plus tags; variants that link to their parent; signed provenance. Licence: Apache 2.0 for this spec and its tools; library skills default to CC BY 4.0. Decided for v0.2 (2026-12-02): MuJoCo as the simulator; a small body-adapter interface with most action words built as standard skills; our own object type list linked to Wikidata; this repository as the master copy. Still open: signing details and simulator tests (see [Open questions](#open-questions-for-v02)).

Keywords **must**, **should** and **may** carry their usual standards meaning: required, recommended, optional.

## Safety scope and manufacturer responsibility

Robot safety is the responsibility of the robot manufacturer, not the RS skill format, library or authoring validator. The manufacturer is responsible for the robot's safety architecture, protective controls, operating limits and safety validation of skill execution on its platform. RS is a task-description and interchange format, not a robot safety standard or certification scheme. This technical scope statement does not determine legal liability or replace applicable safety obligations.

An RS skill **must not** disable, bypass or override manufacturer-provided safety protections. The manufacturer's controller **must** retain authority to reject, limit or stop a requested action, including actions in nested skills and locally adapted variants.

Skill-level `limits`, `abort` conditions and action force caps describe task requirements and constraints; they are not substitutes for the manufacturer's independent safety controls. Passing source validation, matching a capability profile, carrying a valid signature or passing simulator tests does not establish that a skill is safe to execute on a particular robot or in a particular environment.

## Overview

The packet is the same for every robot; what each robot learns stays with that robot unless its owner chooses to share it.

```mermaid
flowchart LR
  subgraph P["Skill packet (shared, same for every robot)"]
    direction TB
    C["1. Contract<br/>name, version, needs, preconditions, success checks"]
    PL["2. Plan<br/>step tree; a step can call another skill"]
    M["3. Motion<br/>movement primitives, relative to objects"]
    MO["4. Learned models (optional)<br/>large files fetched only if usable"]
  end
  subgraph R["Each robot (kept locally)"]
    direction TB
    A["Body adapter<br/>maps steps to its own joints"]
    L["Learning record<br/>tuned motion numbers, success history"]
    S["Share back (opt-in)"]
    A --> L --> S
  end
  P -- install --> R
```

## Worked example

The following sketch shows "open a bottle with an opener". The full illustrative source is [`examples/skills/open-bottle-with-opener.rsk`](../examples/skills/open-bottle-with-opener.rsk). Its key and motion weights are placeholders, so it parses but is not valid, executable or publishable; the estimated packet size has not been measured.

```text
rs 0.2

skill open-bottle-with-opener 1.0.0 {
  id      0192f3a4-7c1e-7b2a-9d4e-5a1f6c3b8e20   # global ID (UUID v7), same for all versions
  title   "Open a capped bottle with a bottle opener"
  class   RS 2.1.2                        # Changing quantity > Divide > Detach a part
  tags    object:bottle object:crown-cap tool:bottle-opener
          body:two-hands domain:kitchen

  needs   ArmMotion x2, GripperMotion x2, Grasping, ForceSensing, Camera
  limits  payload >= 1.0 kg, grip_force >= 40 N

  uses {
    grasp-object  0192f3a4-9a2b-7c3d-8e4f-5a6b7c8d9e01  ^1.0
  }

  objects {
    bottle : Bottle       { has neck : Neck, cap : CrownCap }
    opener : BottleOpener { has lip : Edge, handle : Handle }
  }

  pre     upright(bottle), capped(bottle), reachable(opener)
  effect  not capped(bottle)
  success not capped(bottle) and upright(bottle) within 30 s
  abort   force > 80 N or not upright(bottle)

  plan sequence {
    use grasp-object (target: bottle.neck, hand: left)
    use grasp-object (target: opener.handle, hand: right)
    position opener.lip to bottle.cap.rim  motion: approach
    retry 3 {
      rotate opener about opener.lip by 25 deg  motion: lever  force <= 40 N
      check not capped(bottle)
    }
    release opener
  }

  motion approach : dmp { frame bottle.cap  dims 6  basis 20  duration 1.5 s  weights @w_approach }
  motion lever    : dmp { frame opener.lip  dims 6  basis 15  duration 0.8 s  weights @w_lever }

  data w_approach : f16[120] = b64"..."
  data w_lever    : f16[90]  = b64"..."

  provenance {
    author   "A. Contributor"  key ed25519:3f9a...
    created  2026-10-27
    modified 2026-12-02
    origin   recorded
    licence  CC-BY-4.0
    tested   { simulator "mujoco" robots "generic-humanoid" runs 50 passed 47 }
  }
}
```

How to read it: the header says what the skill is and what a robot needs; `uses` lists the other skills it calls, by global ID; `plan` is the step tree; `use` calls one of those skills (nesting); `position`, `rotate`, `release` and `check` are VDI 2860 action words; each `motion` is a small set of numbers stored in `data`, placed relative to the bottle or opener rather than to any robot's body.

## Grammar rules

The text form is small enough to parse with a hand-written recursive-descent parser that looks one token ahead, so it can be implemented directly in Python, Delphi, C or any other language. The Python reference reader and writer are in [`src/robot_skills/rsk.py`](../src/robot_skills/rsk.py).

### One data model, three spellings

A skill has one **data model**: a tree of maps, lists, strings and numbers described by the [JSON Schema](../src/robot_skills/skill.schema.json). The `.rsk` text form, YAML and JSON are three ways to write that same tree. Readers **must** produce the same model from each form; the validator and the future packet compiler work only on the model.

Two sources are equivalent when their **normalized** models are equal. Normalizing writes every condition in one canonical spelling (`on(cup, shelf)`, single spaces around words and comparisons) and collapses runs of spaces in quantities and ranges. The `.rsk` reader always produces normalized models; YAML and JSON authors may space conditions freely. Comments and formatting are not part of the model and are not kept.

### Lexical rules

- **Encoding:** UTF-8, optionally starting with a byte-order mark. A file is at most 1 MiB.
- **Header:** the first statement **must** be `rs <major>.<minor>`, for example `rs 0.2`. One file holds exactly one `skill` or one `robot`.
- **Comments** start with `#` outside a string and run to the end of the line.
- **Strings** are written in double quotes with JSON escapes (`\"`, `\\`, `\n`, `é`), on one line. `b64"..."` is a base64 string for a `data` block.
- **Words** are runs of letters, digits and `_ . - + @`. A colon joins two words when it has no space on either side (`object:bottle`, `ed25519:3f9a...`); otherwise it is a separator (`motion: approach`, `cup : Cup`). Words carry names, references, numbers, versions, IDs and units; their meaning comes from where they appear.
- **Punctuation:** `{ } ( ) [ ] , :`. **Operators:** `>= <= == != > < = ^ ~`.
- **Names** of skills, roles, parts, failures and profiles are lower-case words joined by hyphens (`open-bottle-with-opener`). Object types and capabilities are CamelCase (`BottleOpener`, `ForceSensing`).
- **Quantities** are a number, a space and a unit from the fixed SI list `m`, `mm`, `deg`, `rad`, `s`, `ms`, `N`, `Nm`, `kg`. A bare number is a count.
- **References** use dots to reach parts of objects (`bottle.cap.rim`) and `@` to point at a `data` block.

### Statements and line breaks

A line break ends a statement, except when:

1. a `(` or `[` is still open,
2. the line ends with a comma, or
3. the next line is indented further than the line that started the statement (a **continuation line**).

The line after a `{` always starts a new statement, and so does the line after a `}`. Blank lines and comment lines are ignored. Indentation means nothing else. This lets long statements wrap naturally:

```text
  tags    object:bottle object:crown-cap tool:bottle-opener
          body:two-hands domain:kitchen                 # continuation line
  rotate bottle.cap about bottle by -720 deg  with right
      torque <= rh.twist(d: 28 mm).reasonable           # continuation line
      on limit: fail not-a-screw-cap
```

### Version ranges

Dependencies and profiles name a **version range**: one or more space-separated terms, all of which must hold.

| Term | Means |
| --- | --- |
| `1.2.0` or `=1.2.0` | exactly 1.2.0 |
| `>=1.2`, `>1.2`, `<=1.2`, `<2.0` | the comparison; a missing patch number counts as 0 |
| `^1.2` | compatible with 1.2: `>=1.2.0 <2.0.0` |
| `^0.3` | `>=0.3.0 <0.4.0` (below 1.0 the minor number is the breaking one) |
| `^0.0.3` | `>=0.0.3 <0.0.4` |

Every version has at least a major and a minor number and no leading zeros. There is no "or", wildcard or `latest`. `^` is the recommended form. Prerelease versions (`1.0.0-beta`) do not satisfy any range until the publication rules define their ordering.

### Calling other skills: `uses`

A skill lists every skill it calls once, in a `uses` block, with the callee's global ID and a version range. Plan steps then call it by that local name:

```text
  uses {
    unscrew-cap     0192f3a5-1b20-7d55-9c2f-3e8a0f7b5d02  ^1.1
    open-crown-cap  0192f3a5-2c30-7e66-ad30-4f9b1a8c6e03  ^1.0
  }
  ...
  use unscrew-cap (target: box)
```

The ID decides which skill is meant; the name is only a local label, so two different skills that share a name cannot be confused. Each called name **must** appear in `uses`; a listed skill that is never called is a warning. A skill **must not** list itself. At publication the library will pin each entry to an exact version and content hash.

### Extensions

Vendor data goes in `ext <vendor> { ... }` blocks, whose content is a JSON-like object (`{ key: value, ... }` with strings, numbers, `true`, `false`, `null`, lists and nested objects). Readers that do not understand an extension **must** ignore it.

When a skill only works if a reader understands an extension, it lists that extension in `requires-ext <vendor>, ...`. A reader that does not understand every listed extension **must** refuse the skill rather than run it without them. Each required extension **must** have an `ext` block.

### Grammar

The EBNF below is complete for skills and robot profiles. `NL` is a statement break as defined above. Terminals in quotes are words or punctuation; `NAME`, `TYPE`, `WORD`, `NUMBER`, `INT`, `UNIT`, `STRING` and `B64` follow the lexical rules.

```ebnf
file        = "rs" major-minor NL ( skill | robot ) ;

(* ---- skills ---- *)
skill       = "skill" NAME semver "{" { section NL } "}" ;
section     = "id" uuid7
            | "title" STRING
            | "class" "RS" class-code
            | "tags" tag { [ "," ] tag }
            | "needs" capability { "," capability }
            | "limits" limit { "," limit }
            | "profile" NAME range { "," NAME range }
            | "failures" NAME { "," NAME }
            | "uses" "{" { NAME uuid7 range NL } "}"
            | "requires-ext" NAME { "," NAME }
            | "objects" "{" { NAME ":" object NL } "}"
            | "pre" condition { "," condition }
            | "effect" condition { "," condition }
            | "success" condition "within" quantity
            | "abort" condition
            | "plan" node
            | "motion" WORD ":" kind "{" { motion-field } "}"
            | "data" WORD ":" numtype "[" INT "]" "=" ( B64 | "[" [ NUMBER { "," NUMBER } ] "]" )
            | "provenance" "{" { provenance-field NL } "}"
            | "ext" NAME value ;
capability  = TYPE [ "x" INT ] ;                     (* written ArmMotion x2 *)
limit       = WORD comparison quantity ;             (* payload >= 1.0 kg *)
object      = TYPE [ "{" "has" part { "," part } "}" ] ;
part        = NAME ":" object ;
motion-field= "frame" reference | "dims" INT | "basis" INT | "duration" quantity
            | ( "weights" | "mean" | "spread" | "points" ) data-ref ;   (* data-ref: @name *)
kind        = "dmp" | "promp" | "spline" | "force" ;
provenance-field
            = "author" STRING "key" WORD
            | ( "created" | "modified" ) date
            | "origin" ( "written" | "recorded" | "learned" )
            | "licence" WORD | "robot" STRING | "region" WORD
            | "parent" "{" "id" uuid7 "version" semver "sha256" WORD [ "skill" NAME ] "}"
            | "tested" "{" "simulator" STRING "robots" STRING { "," STRING }
                           "runs" INT "passed" INT "}" ;

(* ---- plan ---- *)
node        = ( "sequence" | "fallback" | "parallel" ) block
            | ( "retry" | "repeat" ) INT block
            | "select" "{" { "when" condition ":" node NL } [ "else" ":" node NL ] "}"
            | "use" NAME [ "(" arg { "," arg } ")" ] [ "within" quantity ]
                    { "on" "fail" "(" NAME ")" ":" node }
            | "check" condition
            | "say" STRING
            | "wait" quantity
            | verb reference [ ( "to" | "about" | "in" ) reference ] [ "by" quantity ] { option } ;
block       = "{" node { NL node } "}" ;
arg         = "target" ":" reference | "hand" ":" hand ;
option      = "motion" ":" WORD
            | "with" hand
            | ( "force" | "torque" ) "<=" cap
            | "expect" ( "force" | "torque" ) "~" quantity
            | "on" ( "limit" | "slip" ) ":" "fail" NAME
            | "within" quantity ;
cap         = quantity | "rh." NAME [ "(" "d" ":" quantity ")" ] "." ( "weak" | "reasonable" ) ;
hand        = "left" | "right" ;
verb        = (* one of the action words, see "Action words" *) ;

(* ---- conditions ---- *)
condition   = term { "or" term } ;
term        = factor { "and" factor } ;
factor      = { "not" } ( "(" condition ")" | predicate | measurement ) ;
predicate   = WORD "(" argument { "," argument } ")" ;
measurement = ( "force" | "torque" ) comparison quantity ;

(* ---- robot profiles ---- *)
robot       = "robot" NAME semver "{" { robot-section NL } "}" ;
robot-section
            = "body" ( "urdf" | "mjcf" ) STRING
            | "has" capability { "," capability }
            | "limits" WORD quantity { "," WORD quantity }
            | "actions" ( "all" | verb { "," verb } )
            | "ext" NAME value ;

(* ---- shared ---- *)
range       = range-term { range-term } ;           (* see "Version ranges" *)
range-term  = [ ">=" | "<=" | ">" | "<" | "=" | "^" ] major-minor [ "." INT ] ;
value       = STRING | NUMBER | "true" | "false" | "null"
            | "[" [ value { "," value } ] "]"
            | "{" [ key ":" value { "," key ":" value } ] "}" ;
comparison  = ">=" | "<=" | ">" | "<" | "==" | "!=" ;
quantity    = NUMBER UNIT ;
```

Each section appears at most once, except `profile`, `motion`, `data` and `ext`, which may repeat with different names. A `use ... on fail(...)` handler that is itself a `use` takes any further `on fail` lines; write the inner call inside a `sequence { }` to make the nesting clear. Sources marked `rs 0.1` may still give a range after the called name (`use grasp-object >=1.0 (...)`) instead of a `uses` block; `rs 0.2` sources **must** use `uses`.

### Mapping to the data model

| `.rsk` | YAML / JSON model |
| --- | --- |
| `skill open-container 1.2.0 { ... }` | `skill: open-container`, `version: 1.2.0` |
| `needs ArmMotion x2, Camera` | `needs: [ArmMotion x2, Camera]` |
| `profile rs-rh ^1.0` | `profiles: [{name: rs-rh, version: ^1.0}]` |
| `uses { unscrew-cap <id> ^1.1 }` | `uses: {unscrew-cap: {id: <id>, version: ^1.1}}` |
| `requires-ext acme` | `requires_ext: [acme]` |
| `bottle : Bottle { has cap : ScrewCap }` | `objects: {bottle: {type: Bottle, parts: {cap: ScrewCap}}}` |
| `success open(box) within 60 s` | `success: {when: open(box), within: 60 s}` |
| `retry 3 { ... }` | `retry: {times: 3, do: [...]}` |
| `when is(c, CrownCap): use x (target: box)` | `select: {branches: [{when: ..., do: {use: {skill: x, target: box}}}]}` |
| `rotate cap about bottle by -720 deg with right` | `rotate: {what: cap, about: bottle, by: -720 deg, with: right}` |
| `on limit: fail not-a-screw-cap` | `fail_on: {limit: not-a-screw-cap}` |
| `hold cup with left within 2 s` | `hold: {what: cup, with: left, within: 2 s}` |
| `use x (target: box) on fail(r): ...` | `use: {skill: x, target: box, on_fail: [{reason: r, do: ...}]}` |
| `data w : f16[6] = [0, 0, 0, 0, 0, 0]` | `data: {w: {type: f16, count: 6, values: [0, 0, 0, 0, 0, 0]}}` |
| `motion press : force { frame iron.soleplate duration 2 s points @p }` | `motions: {press: {kind: force, frame: iron.soleplate, duration: 2 s, points: "@p"}}` |

Conversions are available from the command line: `rs-validate --emit yaml skill.rsk` prints the YAML form of a valid skill, and `--emit rsk` goes the other way.

## Contract layer

The contract is everything a robot or library needs to decide whether a skill fits, without reading the plan.

| Field | Required | Meaning |
| --- | --- | --- |
| `skill <name> <version>` | must | Name plus semantic version |
| `id` | must | Global unique ID (UUID version 7, RFC 9562) for this skill. It stays the same across versions; a variant gets a new `id` and a `parent` link. Generated by the authoring tool when the skill is first created |
| `title` | must | One line for people |
| `class` | must | One RS class code (see [Classification](#classification)) |
| `tags` | should | Facet tags `facet:value` (see [Classification](#classification)) |
| `needs` | must | Capabilities the robot must have, with counts (`ArmMotion x2`) |
| `limits` | may | Minimum physical limits: payload, reach, grip force |
| `profile` | may | Reference profiles the skill cites, with a version range, such as `profile rs-rh >=1.0` (see [Reasonable Human profile](#reasonable-human-profile)) |
| `failures` | may | Named reasons this skill can fail with, such as `not-a-screw-cap`, so callers can handle each one |
| `uses` | must if the plan calls other skills | Each called skill's local name, global ID and version range (see [Calling other skills](#calling-other-skills-uses)) |
| `requires-ext` | may | Extensions a reader must understand, or else refuse the skill (see [Extensions](#extensions)) |
| `objects` | must | Named roles the skill acts on, each with a type and named parts |
| `pre` | must | Conditions that must hold before starting |
| `effect` | must | Conditions that will hold after success; planners chain skills with these |
| `success` | must | The test that decides the skill worked, with a time limit |
| `abort` | should | Conditions that stop the skill at once (too much force, object fell) |

Conditions are predicates on objects (`upright(bottle)`, `capped(bottle)`), combined with `not`, `and`, `or` and brackets, plus force and torque measurements (`force > 80 N`). Every predicate **must** come from the [predicate registry](#predicates), so a robot never meets a word it cannot test.

### Predicates

A predicate is a yes-or-no question about the scene. The starter list is the registry [`predicates.yaml`](../src/robot_skills/vocabulary/predicates.yaml), version 1.0.0. For each predicate it gives the arguments, the meaning, a default tolerance, and the **ground truth**: how a simulator test decides it from the exact scene state.

| Predicate | Arguments | True when | Default tolerance |
| --- | --- | --- | --- |
| `is(x, Type)` | object, type | x is of that type or a subtype | |
| `upright(x)` | object | x's z axis points up | 10 deg |
| `capped(x)` | object | x's closure is attached and closed | |
| `open(x)` | object | x can be passed through or poured from | |
| `closed(x)` | object | x is shut | |
| `holding(x, hand)` | object, `left` or `right` | that hand grasps x firmly enough to lift it | |
| `hand-empty(hand)` | `left` or `right` | that hand holds nothing | |
| `reachable(x)` | object | a hand can get to x without walking | |
| `on(x, y)` | object, object | x rests on and is supported by y | 5 mm |
| `in(x, y)` | object, object | x is inside y | |
| `near(x, y)` | object, object | x and y are close | 0.10 m |
| `touching(x, y)` | object, object | x and y are in contact | 2 mm |
| `visible(x)` | object | x is in camera view and at most half hidden | 50 % hidden |
| `contains(x, Type)` | object, type | x holds something of that type, as in `contains(cup, Liquid)` | |
| `empty(x)` | object | container x holds nothing | |
| `stable(x)` | object | x is at rest and will stay put if left alone | 5 mm/s for 0.5 s |

**How a robot proves a predicate is its own business**, usually with cameras and force sensing. It answers each one with **true**, **false** or **unknown**; the rules for unknown are in [How a plan runs](#how-a-plan-runs). A robot **may** use stricter tolerances than the defaults, never looser ones. New predicates are added to the registry by review, like class codes, and the registry has its own version.

### Object types

Object types come from the registry [`object-types.yaml`](../src/robot_skills/vocabulary/object-types.yaml), version 1.0.0. Types form a tree under `Object`. The first level is `Container`, `Closure`, `Tool`, `Garment`, `Support`, `Feature` and `Material`; for example `Closure` has the subtypes `CrownCap`, `ScrewCap`, `RingPull` and `CanLid`. For each type the registry gives:

- its **parent** type,
- its **standard parts** with their types, for example a `Bottle` has `body : Surface`, `neck : Neck` and `cap : Closure`,
- its **frame**: where the origin sits and which way the axes point, for example a `Closure` has its origin at the centre of its outer face, with z pointing away from the container,
- optionally its **Wikidata ID**, which links the type to a global vocabulary. Links are added as each one is checked.

A type without its own frame uses its parent's. A skill declares the objects it acts on with registry types, and **may** name extra parts of its own. A type that is not in the registry yet is a warning, not an error, so authors can propose new types in the same pull request as a new skill.

## Plan layer

The plan is a tree: control nodes decide order, and leaves are actions, checks or calls to other skills. The structure follows behavior trees, so it maps directly onto BehaviorTree.CPP or py_trees at run time.

### Control nodes

| Node | Behaviour |
| --- | --- |
| `sequence { }` | Run children in order; fail as soon as one fails |
| `select { when ...: ... else: ... }` | Check each `when` condition in order and run only the first branch whose condition holds now; run `else` if none does; fail if there is no `else` |
| `fallback { }` | Try children in order; succeed as soon as one succeeds (for alternatives, such as "use the opener, else use a spoon") |
| `parallel { }` | Run children at the same time, such as two hands; succeed when all succeed |
| `retry N { }` | Run the block up to N times in total, stopping at the first success |
| `repeat N { }` | Run the block exactly N times |
| `use <skill> (args)` | Run a skill listed in `uses`; its success and effects count as this step's |
| `use ... on fail(<reason>): <node>` | If the called skill fails with that named reason, run the node instead; the step's result is the node's result. Other failures pass up unchanged |
| `check <condition>` | Succeed if the condition holds now |
| `... within <time>` | On any action or `use`: fail with `timeout` if the step has not finished in time |

### How a plan runs

A plan runs like a behaviour tree, the same model as BehaviorTree.CPP and ROS 2 navigation, so RS plans map directly onto existing engines.

**Ticks and status.** The robot's controller runs the tree in **ticks**, many times a second. On each tick a node reports **running**, **success** or **failure**. A failure always carries a **reason**: one of the skill's declared `failures`, or a built-in reason:

| Built-in reason | When |
| --- | --- |
| `precondition` | A `pre` condition was not true when the skill started; the plan never ran |
| `not-achieved` | The plan finished, but `success` did not become true within its time |
| `timeout` | A step's `within` time ran out |
| `aborted` | An `abort` condition became true |
| `cancelled` | The caller or the robot owner stopped the skill |
| `no-branch` | No `select` branch matched and there is no `else` |
| `lost-observation` | An `abort` condition stayed unknown for more than 1 s |

**Order of checks on every tick:**

1. Robot and manufacturer safety limits, always first and outside RS.
2. The `abort` conditions of every skill on the call stack, outermost first. If any is true, the whole stack stops with `aborted`. An inner skill cannot switch off an outer skill's abort.
3. The plan tree itself.

A robot **should** check abort conditions at least every 50 ms.

**Starting and finishing.** Before the plan runs, every `pre` condition must be true, or the skill fails with `precondition`. When the plan succeeds, the `success` condition must become true within its `within` time, or the skill fails with `not-achieved`. Only then do the `effect` conditions count as achieved.

**Unknown answers.** A robot may not know whether a condition holds, for example when the object is hidden. Unknown always takes the cautious side:

- `check`, `pre` and `success` treat unknown as **false**.
- `select` treats unknown as **false**, so a branch is never taken on a guess.
- `abort` treats unknown as **false** for up to 1 s, then fails with `lost-observation`. Losing sight of a bottle mid-pour must stop the pour, not continue blind.
- `not unknown` is still unknown. `true or unknown` is true, and `false and unknown` is false.

**Control nodes in detail:**

- `sequence` fails with the failing child's reason.
- `fallback` tries the next child after a failure. If every child fails, it fails with the last child's reason.
- `select` evaluates its conditions once, when it starts, in order. It runs only the chosen branch and never re-chooses mid-way.
- `parallel` starts all children together and succeeds when all succeed. When one fails, the others are halted, and the node fails with the first failure's reason.
- `retry N` runs its block up to N times in total. It does not retry after `aborted` or `cancelled`.
- `repeat N` runs its block N times and fails as soon as one run fails.

**Halting.** When a running node is stopped, because a sibling failed, an abort fired or the skill was cancelled, each running action **must** come to a safe hold. Hands keep their grip unless releasing is safe, and motion stops smoothly. What counts as safe is the manufacturer's decision.

**Shared hands.** Branches of a `parallel` **must not** use the same hand. The validator checks this from `with` and `hand:` arguments.

**Nested skills.** A `use` runs the called skill with all of these rules. Its result and reason become the step's result, and `on fail(reason)` can handle a named reason. The caller's abort conditions keep running while the callee runs. A callee can never raise a limit the caller or the robot has set.

### Choosing between skills: `select` versus `fallback`

Use `select` when the robot can tell **before acting** which way to go, for example from the type of cap it sees. Use `fallback` only when the right choice can be found out by trying, and a failed attempt is harmless. With physical objects a failed try can spill or break things, so `select` is preferred.

A common pattern is a thin "chooser" skill that looks at an object and calls the specific skill for it. Specific skills are split by **mechanism**, not by container: unscrewing a bottle cap and a jar lid is one skill with different size and torque, while a crown cap, a ring-pull and a can opener are separate skills.

```text
skill open-container 1.2.0 {
  id      0192f3a5-0a10-7c44-8b1e-2f7d9e6a4c01
  title   "Open a closed container"
  class   RS 2.1.2
  uses {
    open-crown-cap  0192f3a5-2c30-7e66-ad30-4f9b1a8c6e03  ^1.0
    unscrew-cap     0192f3a5-1b20-7d55-9c2f-3e8a0f7b5d02  ^1.1
    pull-ring-tab   0192f3a5-3d40-7f77-be41-5a0c2b9d7f04  ^1.0
    open-tin-can    0192f3a5-4e50-7088-8f52-6b1d3c0e8a05  ^1.0
  }
  objects { box : Container { has closure : Closure } }
  pre     closed(box)
  effect  open(box)
  success open(box) within 60 s

  plan sequence {
    inspect box.closure
    select {
      when is(box.closure, CrownCap): use open-crown-cap (target: box)
      when is(box.closure, ScrewCap): use unscrew-cap (target: box)
        on fail(not-a-screw-cap): use open-crown-cap (target: box)
      when is(box.closure, RingPull): use pull-ring-tab (target: box)
      when is(box.closure, CanLid):   use open-tin-can (target: box)
    }
    check open(box)
  }
}
```

`is(<object>, <Type>)` is true when the object is of that type or a subtype of it. Object types form a tree (see [Object types](#object-types)), so skills can be written for a general type and still match specific ones.

The `on fail(not-a-screw-cap)` handler covers a closure the camera misjudged. `unscrew-cap` ends with that reason when it reaches a Reasonable Human torque and the cap has not turned (see [Reasonable Human profile](#reasonable-human-profile)), so the chooser tries the crown-cap skill instead of applying more force.

The chooser deliberately has no `else`: an unsupported closure makes `select` fail instead of treating a spoken explanation as successful opening. The final check verifies the promised effect. The called skills are illustrative dependencies, not supplied implementations; the chooser's needs cannot be considered complete until those dependencies and their requirements are resolved.

### Action words (from VDI 2860)

Every action leaf **must** use one of these verbs. They are the shared vocabulary. A robot does not implement them one by one: it implements the ten [body adapter](#body-adapter) calls, and each verb is built from those. English names are working translations of the handling functions in VDI 2860:1990-05. That guideline has since been withdrawn without a named successor; RS uses it only as a source of vocabulary, not as a requirement. The English names are provisional until checked against the German terms.

| VDI 2860 group | RS verbs | Example |
| --- | --- | --- |
| Storing | `store`, `stack`, `retrieve` | `store cup in cupboard.shelf` |
| Changing quantity | `separate`, `allocate`, `combine`, `sort` | `combine lid with jar` |
| Moving | `rotate`, `shift`, `orient`, `position`, `order`, `guide`, `convey` | `rotate opener about opener.lip by 25 deg` |
| Securing | `hold`, `release`, `clamp`, `unclamp` | `hold bottle.neck with left` |
| Checking | `inspect`, `measure`, `count` | `measure shirt.wrinkles` |
| RS additions (not in VDI 2860) | `apply` (force or heat to a surface), `walk`, `look-at`, `say`, `wait` | `apply iron to shirt.front with 20 N` |

Action options: `motion: <name>` picks the movement, `force <= <q>` caps force, `torque <= <q>` caps torque, `speed <= <q>` caps speed, `with <hand>` names a hand. A cap may cite the Reasonable Human profile instead of a number. `expect force ~ <q>` or `expect torque ~ <q>` gives the value the object normally needs. `on limit: fail <reason>` and `on slip: fail <reason>` end the action with a named reason (see below). A robot **may** perform an action with its own controller when no motion is given.

### Reasonable Human profile

**Human-level force is a test of the skill's assumptions.** Household objects are made to be opened and moved by people, including weak ones. If a robot reaches the force or torque a healthy adult would use and the object has not moved, the likeliest cause is a wrong assumption: not a screw cap, a hidden lock, the wrong direction. The skill **must** then stop and fail with a named reason so its caller can choose another way. It **must not** keep increasing force.

The values come from the **RS Reasonable Human (RS-RH)** reference profile, [`profiles/rs-rh.yaml`](../profiles/rs-rh.yaml). It is versioned like a skill, and its values are traced to published sources ([findings](../docs/reasonable-human.md)). Version 1.0 has one profile, healthy adults. Each action has two levels:

| Level | Meaning |
| --- | --- |
| `weak` | What a frail adult can manage. Household products should give way at or below it |
| `reasonable` | The effort a healthy adult uses before suspecting something is wrong; the target is near the adult mean |

| Action | Quantity | Weak | Reasonable |
| --- | --- | --- | --- |
| `grip` (power grip, one hand) | force | 184 N | 250 N |
| `push-arm` / `pull-arm` (trunk supported) | force | 186 / 169 N | 275 / 225 N |
| `push-arm-free` / `pull-arm-free` (no support) | force | 30 / 28 N | 62 / 55 N |
| `push-body` / `pull-body` (standing) | force | 119 / 96 N | 200 / 145 N |
| `twist` (round lid, per 66 mm diameter) | torque | 3.6 Nm | 6.5 Nm |

A skill cites a value as `rh.<action>.<level>`. Twisting depends on lid size, so `twist` takes a diameter, `rh.twist(d: 28 mm).reasonable`, and scales by d / 66 mm for diameters from 20 to 110 mm. A 28 mm drink cap gives about 2.8 Nm. That scaling is an estimate, and small-cap data should replace it.

```text
skill unscrew-cap 1.1.0 {
  profile  rs-rh ^1.0
  failures not-a-screw-cap, regrasp

  plan sequence {
    hold bottle.body with left   force <= rh.grip.reasonable
    hold bottle.cap  with right  force <= rh.grip.reasonable
    rotate bottle.cap about bottle by -720 deg  with right
        expect torque ~ 1.0 Nm
        torque <= rh.twist(d: 28 mm).reasonable
        on limit: fail not-a-screw-cap
        on slip:  fail regrasp
    check not capped(bottle)
  }
}
```

**Limit and slip events.** An action **reaches its limit** when the measured force or torque has been at its cap for 0.5 s while the action has progressed less than 2 deg or 2 mm. It **slips** when the hand moves relative to the object it holds. A slip is a grip problem, not a wrong assumption, so it has its own reason. A robot's controller **may** use stricter values for both.

**Four force zones.** Below `expect` is normal. Between `expect` and the cap, the robot continues slowly. At the cap with no progress, the action fails with its reason. The `abort` condition, the object's fragility and the manufacturer's safety limits remain a separate hard stop and may be lower than any RS-RH value.

**Rules:**

- RS-RH values are belief tests for objects. They are **not** safety limits and **not** allowed forces on a person; contact with people is governed by the manufacturer and standards such as ISO/TS 15066.
- `expect` **must not** be above the action's cap.
- Local learning **may** change a skill's `expect` value but **must not** raise a cap above the cited RS-RH value. Going further needs a different skill, such as using a jar opener.
- If a robot's rated force is below a cited RS-RH value, the robot reaches its own limit first. Its failure **should** say that the robot's limit was hit, so it is not mistaken for a wrong assumption.
- A robot **should** record each named failure in its learning record. Shared with the library, repeated `not-a-screw-cap` results show which perception skills misjudge closures.

## Motion layer

Motions describe where the hand or tool goes, relative to an object, never joint angles of a particular robot. Each robot's body adapter turns that path into its own joint moves (inverse kinematics), which is what lets one skill run on different bodies.

The equations and constants below are exact, so two implementations given the same motion and data produce the same path. The Python [reference evaluator](../src/robot_skills/motion.py) implements them, and the [golden files](../tests/golden/) hold its output for five test motions. **An implementation conforms when it reproduces every golden file** to within 1 mm in position, 0.01 rad in orientation, 0.5 mm in gripper opening and 0.1 N or 0.01 Nm in force and torque.

### Motion kinds

| Kind | Stores | Typical size | Use for |
| --- | --- | --- | --- |
| `dmp` | Dynamic movement primitive: basis-function weights per dimension | 6 dims x 15 to 30 weights, about 200 to 400 bytes at f16 | Smooth movements that must adapt to a new start or goal |
| `promp` | Probabilistic movement primitive: mean and spread of weights | About twice a `dmp` | Movements with natural variation, learned from several demonstrations |
| `spline` | A few waypoints with times | 32 or 36 bytes per waypoint | Simple point-to-point moves, hand-written skills |
| `force` | Force and torque over time | 28 bytes per point | Pressing, levering, ironing |

| Kind | Fields |
| --- | --- |
| `dmp` | `frame`, `dims` (6 or 7), `basis`, `duration`, `weights @data` |
| `promp` | `frame`, `dims` (6 or 7), `basis`, `duration`, `mean @data`, `spread @data` |
| `spline` | `frame`, `dims` (6 or 7), `duration`, `points @data` |
| `force` | `frame`, `duration`, `points @data` |

### Frames, units and dimensions

- **Frame:** every motion is expressed in the frame of the object part named by `frame`, as defined in the [object types](#object-types). Positions are in metres and angles in radians, with right-handed axes.
- **Dimensions:** 6 means position x, y, z plus 3 rotation dimensions. 7 adds the gripper opening in metres as the last dimension.
- **Orientation** is a unit quaternion (w, x, y, z). Where it is stored as three numbers (DMP weights, ProMP values), those are the axes of a rotation vector.
- **Numbers:** data blocks hold IEEE 754 values (binary16 for `f16`, binary32 for `f32`) or signed 16-bit integers, little-endian. A value written in a list is first rounded to the block's type, so a list and the same numbers in base64 mean exactly the same thing.
- **Layout:** weights and means are stored dimension by dimension: all `basis` values for x, then for y, z, the three rotation dimensions and the gripper.

### Timing

The reference integrates with a fixed step of 1 ms and samples at 100 Hz, from t = 0 to exactly the motion's `duration`. Robots may integrate at any rate that stays within the tolerances above.

### `dmp`: dynamic movement primitive

A discrete DMP after Ijspeert et al. (2013), with orientation handled as a quaternion DMP after Ude et al. (2014). It moves from the robot's current pose (the **start**, expressed in the motion's frame) to a **goal**. The goal is the pose of the action's target (`to`) in the frame, or the frame's origin when the action has no target.

Constants: αz = 25, βz = αz / 4 = 6.25, αx = ln 100 ≈ 4.605, τ = `duration` in seconds.

Phase, position and gripper dimensions, each with its own weights:

```math
\tau \dot{x} = -\alpha_x x, \qquad
\tau \dot{z} = \alpha_z\big(\beta_z (g - y) - z\big) + f(x), \qquad
\tau \dot{y} = z
```

Orientation, with η the scaled angular velocity:

```math
\tau \dot{\eta} = \alpha_z\big(\beta_z \, 2\log(q_g \bar{q}) - \eta\big) + f_o(x), \qquad
q(t + \Delta t) = \exp\!\Big(\frac{\Delta t}{2\tau}\,\eta\Big)\, q(t)
```

Forcing term for each dimension, with N = `basis` weights wᵢ:

```math
f(x) = x \, \frac{\sum_i \psi_i(x)\, w_i}{\sum_i \psi_i(x)}, \qquad
\psi_i(x) = \exp\!\big(-h_i (x - c_i)^2\big)
```

The centres are spaced evenly in time, cᵢ = exp(−αx (i − 1) / (N − 1)) for i = 1 … N. The widths are hᵢ = 1 / (cᵢ₊₁ − cᵢ)², and h_N = h_{N−1}. With N = 1, c₁ = 1 and h₁ = 1. log and exp are the quaternion logarithm and exponential, where log(cos θ, sin θ **u**) = θ**u**, taken the short way round. The forcing term is **not** scaled by (g − y₀). Weights are absolute values in the motion's frame, which avoids the known failure when the start equals the goal.

At start, z = 0, η = 0 and x = 1. Each 1 ms step uses explicit Euler with the values at the start of the step. At the end of `duration` the phase is 0.01, and the motion has nearly reached the goal. A robot **may** keep integrating for up to half the duration again so that it settles.

### `promp`: probabilistic movement primitive

After Paraschos et al. (2013). With phase φ = t / `duration` and N = `basis`, each dimension d is a weighted sum of normalized Gaussians:

```math
y_d(\phi) = \sum_i \Phi_i(\phi)\, \mu_{d,i}, \qquad
\Phi_i(\phi) = \frac{b_i(\phi)}{\sum_j b_j(\phi)}, \qquad
b_i(\phi) = \exp\!\Big(-\frac{(\phi - c_i)^2}{2\sigma^2}\Big)
```

Here cᵢ = (i − 1)/(N − 1) and σ = 1/(N − 1); with N = 1, Φ₁ = 1. `mean` holds the μ values and `spread` holds one standard deviation per weight. The spread of the path is the square root of Σᵢ (Φᵢ sᵢ)², with the weights treated as independent. The robot follows the mean path. The spread tells it how far it may adapt, for example to pass through a via point. The rotation dimensions are a rotation vector **r**, and the orientation is exp(**r**/2).

### `spline`: timed waypoints

`points` holds rows of t, x, y, z, qw, qx, qy, qz, plus the gripper opening when `dims` is 7. Times start at 0, increase strictly and end at `duration`. Positions and the gripper follow a cubic Hermite curve. The tangent at an inner waypoint k is (p_{k+1} − p_{k−1}) / (t_{k+1} − t_{k−1}), and the tangents at the first and last waypoints are zero, so the motion starts and ends at rest. Orientation follows a slerp between neighbouring waypoints, the short way round. Quaternions **must** be unit length to within 0.001.

### `force`: force and torque profile

`points` holds rows of t, fx, fy, fz, τx, τy, τz in N and Nm, along the frame's axes. The values are interpolated linearly. They are set points for the robot's force controller, which keeps the action's `force` and `torque` caps and the Reasonable Human rules in charge.

### Data blocks and checks

`data <name> : <type>[<count>]` holds numbers as `f16`, `f32` or `i16`, written in base64 or as a list. f16 is the default for weights and halves the storage compared with f32. Quantizing weights does not guarantee a particular end-effector accuracy, so check against the task's tolerances, and use f32 where more precision is needed. **Spline and force points must be f32**, because their times have to be exact.

The validator checks that every motion names existing data blocks, that the counts match (`dims × basis` for `dmp` and `promp`), that ProMP spreads are not negative, and that spline and force rows are complete, timed correctly and, for splines, have unit quaternions.

To look at a motion, `python -m robot_skills.motion skill.rsk approach` prints its samples as CSV, ready to load into a viewer.

## Robot capabilities

Each robot publishes a short profile: what it has, its physical limits and the action verbs it implements natively. A skill states what it needs. The capability names come from RoboEarth's [SRDL](https://knowrob.org/srdl2_tutorial), simplified to plain names, and are listed in the registry [`capabilities.yaml`](../src/robot_skills/vocabulary/capabilities.yaml), version 1.0.0. Example: [`examples/robots/generic-humanoid.rsk`](../examples/robots/generic-humanoid.rsk).

```text
rs 0.2

robot generic-humanoid 1.0.0 {
  body    urdf "generic-humanoid.urdf"     # existing body description, reused as is
  has     BaseMotion, Walking, ArmMotion x2, GripperMotion x2, Grasping,
          FingerMotion x2, ForceSensing, Camera, DepthCamera, Microphone, Speaker
  limits  payload 3.0 kg, reach 0.7 m, grip_force 60 N
  actions all                              # implements every action verb natively
}
```

A robot profile has a semantic version, a body file (`urdf` or `mjcf`), the capabilities it has with counts, its physical limits and the action verbs it implements natively (`all` or a list). Its grammar is part of [Grammar rules](#grammar); the [robot schema](../src/robot_skills/robot.schema.json) defines its data model.

| Capability | Meaning | Implied by |
| --- | --- | --- |
| `BaseMotion` | Moves the whole body from place to place, on wheels or legs | `Walking` |
| `Walking` | Moves on legs | |
| `ArmMotion` | One arm that can place its end effector within reach | |
| `GripperMotion` | One gripper or hand that can close and open | |
| `FingerMotion` | One hand with individually controlled fingers | |
| `Grasping` | One arm with a gripper, able to pick up and hold | `ArmMotion` + `GripperMotion`, per set |
| `Bimanual` | Two arms with grippers working on one object | `ArmMotion x2` + `GripperMotion x2`, per set |
| `ForceSensing` | Measures force and torque at the hand | |
| `TactileSensing` | Senses contact and slip on fingers or pads | |
| `Camera`, `DepthCamera` | Sees the scene; measures distance | |
| `Microphone`, `Speaker` | Hears; speaks | |

**Counting (from SRDL).** A capability is present `n` times when the profile lists it `n` times (no count means 1), or when the robot has `n` complete sets of what it is made of: `ArmMotion x2` and `GripperMotion x2` give `Grasping x2` and `Bimanual x1`, while `ArmMotion x2` and `GripperMotion x1` give only `Grasping x1`. Listing a composite capability also brings its parts: a profile that lists `Grasping x2` has two arms and two grippers. `Walking` counts as `BaseMotion`. New names are added to the registry by review, like class codes.

### Capability matching

Matching happens in two stages, because a library has to filter skills without a robot present, but only the robot can see the actual scene.

**1. Catalogue match** uses only the skill, the robot profile and the skills it calls. It needs no robot, so the library runs it to filter and rank. A skill matches when all of these hold:

- Every entry in `needs` is present, with its count.
- The plan's hands are present. A plan that names `n` different hands in `with` and `hand:` needs `ArmMotion xn` and `GripperMotion xn`. Hands are named, and parallel branches cannot share one ([How a plan runs](#how-a-plan-runs)), so this one count covers both sequence and parallel.
- Every action's verb is possible. Each verb lists the capabilities it needs in the registry (`hold` needs `Grasping`, `apply` needs `ArmMotion` and `ForceSensing`, `say` needs `Speaker`; the full list is in [Body adapter](#body-adapter)). An action with a force or torque cap, an `expect` value or an `on limit` handler also needs `ForceSensing`, because without it the robot cannot keep the cap or notice the limit. These come from the plan itself, so a `needs` line that forgot one does not let the skill through.
- Every skill `limits` value is met by the robot's `limits`.
- Every called skill matches, found by its `uses` ID and version range in the library.

`select` and `fallback` are alternatives: such a node is usable when at least one of its branches is, and the matcher reports each branch, so a chooser skill such as `open-container` can be offered to a robot that handles only some closures ("1 of 4 alternatives usable"). `on fail` handlers are reported the same way but are not needed for a match.

The result is one of four values:

| Result | Meaning |
| --- | --- |
| `match` | Everything is present, including every branch |
| `partial` | At least one complete path works; some branches or handlers do not, or are not checked |
| `unchecked` | Nothing is known to be missing, but something could not be checked: a called skill was not found, or the robot profile does not state a limit the skill needs |
| `no-match` | Something required is missing. The report names each one, such as "The skill needs ArmMotion x2; the robot has x1", so the library can suggest a variant that avoids it |

A library **should** list `match` and `partial` skills for a robot, and **may** list `unchecked` ones with a warning. A call that leads back into a skill already on the call stack is a `no-match`.

**2. Runtime preflight** is run by the robot just before the skill starts, through the body adapter. The skill **must not** start unless all of these hold:

- The body's state (`status` of handle 0) is not faulted or halted.
- Every hand the plan names, and every top-level object, can be located. Parts may be located later, when an action needs them.
- Every `pre` condition is true. Unknown counts as false, as everywhere else.
- No `abort` condition is already true.

If preflight fails, the skill fails with `precondition`, or with `aborted` if an abort condition already holds, and the plan never runs.

The reference implementation is [`robot_skills.match`](../src/robot_skills/match.py): `match()`, `preflight()`, a `Library` resolver over folders of skill files, and the command `python -m robot_skills.match robot.rsk skill.rsk --library examples/skills`.

## Body adapter

The body adapter is the code a robot maker writes once so that RS skills can run on their robot. It has ten calls. Everything else, including most action verbs, is built from them, so the interface stays small, every robot implements it the same way, and porting means writing these ten calls. The interface is defined in C, in [`include/rs_body.h`](../include/rs_body.h), because almost every language can call C. A Delphi translation is in [`bindings/delphi/RS.Body.pas`](../bindings/delphi/RS.Body.pas), and a Python reference with a scripted test body is in [`robot_skills.body`](../src/robot_skills/body.py).

| Call | What it does | Returns |
| --- | --- | --- |
| `locate` | Finds an object, part or effector | Its pose in the world frame, or not found |
| `evaluate` | Answers a registry predicate, such as `upright(bottle)` | True, false or unknown |
| `move` | Follows a path with one effector, under caps | An action handle |
| `grasp` | Closes a hand on an object or part, under a force cap | An action handle |
| `release` | Opens a hand | An action handle |
| `apply` | Presses or twists with a hand, following a wrench profile | An action handle |
| `read-wrench` | Measures force and torque at a hand now | A wrench, or not available |
| `say` | Speaks a sentence | An action handle |
| `halt` | Stops one action, or all of them, and comes to a safe hold | |
| `status` | Reports an action's state, or the body's state for handle 0 | Running, succeeded, failed (with an event), idle, halted or faulted |

**Rules for every call:**

- Calls **must not** block. `move`, `grasp`, `release`, `apply` and `say` start an action and return its handle at once; the plan engine polls `status` on each tick. `halt` **may** be called from any thread at any time; all other calls come from one thread.
- Units are SI. Orientations are unit quaternions in the order w, x, y, z. Paths are the motion evaluator's 100 Hz samples ([Motion layer](#motion-layer)), in the frame of the object the call names; the adapter locates that frame when the call starts.
- Caps passed in can only lower the robot's own limits. The adapter keeps every manufacturer safety limit itself.
- When an action fails, `status` gives an event: `limit` (at a cap with no progress, as defined in [Reasonable Human profile](#reasonable-human-profile)), `slip`, `robot-limit` (the robot's own rated limit came first), `lost` (the frame object could not be seen), `unreachable` or `other`. The plan engine turns `limit` and `slip` into the action's `on limit` and `on slip` reasons.
- Effectors are `left`, `right`, `base` (the whole body, for `walk`) and `head` (for `look-at`). A body without one returns "not found".
- Strings are UTF-8. Every enumerated value is a 32-bit integer, so the layout is the same in C, Delphi and Python; the tests check the record sizes and offsets in all three.
- A shared library exports one function, `rs_body_v1`, that returns the table of calls. The table starts with the ABI version, 1.

**How the action verbs are built.** A robot **may** implement any verb natively; its profile's `actions` line says which. Every other verb is run by a standard RS verb skill built only from the body calls. Those standard skills will be published in the library with the simulator work in v0.3. The capabilities each verb needs are the same either way.

| Verbs | Needs | Built from |
| --- | --- | --- |
| `store`, `stack`, `retrieve`, `separate`, `allocate`, `combine`, `sort`, `order` | `Grasping` | `locate`, `move`, `grasp`, `release` |
| `rotate`, `shift`, `orient`, `position`, `guide`, `convey` | `Grasping` | `locate`, `move` |
| `hold`, `clamp` | `Grasping` | `locate`, `move`, `grasp` |
| `release`, `unclamp` | `GripperMotion` | `release` |
| `inspect`, `measure`, `count` | `Camera` | `locate` |
| `apply` | `ArmMotion`, `ForceSensing` | `locate`, `move`, `apply`, `read-wrench` |
| `walk` | `BaseMotion` | `locate`, `move` (effector `base`) |
| `look-at` | `Camera` | `locate`, `move` (effector `head`) |
| `say` | `Speaker` | `say` |
| `wait` | nothing | |

Every verb also uses `evaluate`, `status` and `halt`.

## Classification

Every skill has one class code for what it mainly does, plus tags for everything else. Classes 1 to 5 follow the five VDI 2860 groups, so the class matches the action words; 6 to 8 are RS additions for work VDI 2860 does not cover.

| Code | Class | Example sub-classes |
| --- | --- | --- |
| RS 0 | Complete tasks (jobs combining several classes) | 0.1 meal preparation, 0.2 laundry cycle |
| RS 1 | Storing | 1.1 put away, 1.2 stack, 1.3 retrieve |
| RS 2 | Changing quantity | 2.1 divide (2.1.2 detach a part: open a bottle), 2.2 combine, 2.3 allocate, 2.4 sort |
| RS 3 | Moving | 3.1 rotate, 3.2 shift, 3.3 orient, 3.4 position, 3.5 guide, 3.6 carry |
| RS 4 | Securing | 4.1 hold, 4.2 release, 4.3 clamp, 4.4 unclamp (4.1.1 grasp an object) |
| RS 5 | Checking | 5.1 inspect, 5.2 measure, 5.3 count |
| RS 6 | Processing: changing an object's shape or state | 6.1 press and smooth (6.1.1 iron a garment), 6.2 cut, 6.3 fold, 6.4 clean, 6.5 mix |
| RS 7 | Getting around | 7.1 walk, 7.2 climb stairs, 7.3 open doors |
| RS 8 | Working with people | 8.1 hand over, 8.2 assist, 8.3 speak and listen |
| RS 9 | Reserved for experiments | 9.x free for trials before a code is assigned |

**Open-ended rule:** any branch can grow deeper (`RS 6.1.1.3`), so the system never runs out of room. Anyone can propose a new code; the library assigns it after review, and a code is never reused once retired.

**Tags** cover the other dimensions and are what people mostly search by:

| Facet | Examples |
| --- | --- |
| `domain` | home, kitchen, laundry, factory, care, garden |
| `object` | bottle, shirt, cup |
| `tool` | bottle-opener, iron |
| `body` | one-hand, two-hands, standing, seated |
| `material` | glass, fabric, food |
| `risk` | heat, sharp, fragile, near-people |

The code says what the robot physically does; the setting (home, laundry, factory) is the `domain` tag.

## Lifecycle, variants, provenance and signing

A robot can change a skill freely for its own use; a change only reaches other robots after it is signed by its owner, re-tested and countersigned by the library.

```mermaid
flowchart LR
  subgraph LIB[Library]
    direction TB
    L1["Open library<br/>signed skills, found by class and tags"]
    L2["Countersign and list<br/>library signs; the variant goes live"]
    L3["Re-test in simulator<br/>success checks on reference robots"]
    L4["Receive variant<br/>owner signs; parent link and provenance"]
    L4 --> L3 --> L2 --> L1
  end
  subgraph ROB[Each robot]
    direction TB
    R1["Download and verify<br/>check signatures and the robot's needs"]
    R2["Try<br/>in the simulator first, then for real"]
    R3["Adapt to local tools<br/>swap tools, retune motion numbers"]
    R4["Keep locally<br/>learning record stays on the robot"]
    R1 --> R2 --> R3 --> R4
  end
  L1 -- download --> R1
  R4 -- "publish (opt-in)" --> L4
```

**Variants.** A published adaptation gets a new `id` and its own version history. Its name may stay the same or change; names alone are not unique identities. A `parent` line identifies the exact version it came from (skill ID, version and content hash; a name may also be included for display). A new version of the same skill keeps its existing `id`. The library shows variants as a family tree, so a good adaptation (say, for a lever-style opener) sits beside the original instead of replacing it.

**Learning record.** Kept on the robot in a separate `.rsl` file: retuned motion numbers, tool swaps, success and failure counts. It is not shared unless the owner publishes a variant, at which point the useful parts are folded into the new version.

**Provenance block (must be present in every published skill):**

| Field | Required | Content |
| --- | --- | --- |
| `author` | must | Display name and public key |
| `created`, `modified` | must | Dates (ISO 8601) |
| `parent` | must for variants | Skill ID, version and SHA-256 hash of the parent packet; optional display name |
| `origin` | must | `written`, `recorded` (from a person) or `learned` (by a robot), with details |
| `robot` | should | Robot model the skill was made or adapted on |
| `region` | may | Country or region code only, never an address |
| `tested` | must for library listing | Simulator, reference robots, runs and passes |
| `licence` | must | CC-BY-4.0 by default; CC0-1.0 allowed |

**Signing.** The packet's content is hashed (SHA-256) and signed with the author's Ed25519 key. The library adds a second signature after its tests pass. A robot **should** refuse a skill without a valid author signature, and **may** be set to require the library signature too. A changed byte breaks the signature, so a tampered skill is detected before it runs.

## Skills recorded from a person

A recorded skill is an ordinary RS skill; the only difference is its `origin`, which says how it was captured so others can judge and repeat it. The raw video and audio are never inside the packet. The detailed `origin recorded { ... }` block below is still a proposal; v0.2's grammar so far accepts only `origin recorded`.

```text
origin recorded {
  devices     camera x2, microphone          # e.g. two phones and a headset
  tracking    hands, body, objects           # what was tracked
  demos       5                              # number of demonstrations used
  narration   yes                            # speech used to name and split steps
  tool        "rs-record 0.1"                # software that produced the skill
  recording   sha256:9b1c...  licence CC-BY-4.0  optional
}
```

- `recording` **may** point to the raw dataset by hash, stored elsewhere (for example in LeRobot dataset format), so the skill can be regenerated or improved later. It **must not** be required to run the skill.
- Faces and voices in a recording are personal data. The recording tool **should** blur faces and drop audio after transcription by default, and the person recorded **must** consent before a recording is linked from the library.
- The recording pipeline itself (tracking, splitting into steps, fitting motions) is tooling, not part of the format.

## Binary packet and YAML form

The intended conversion is from `.rsk` text, or the same content in YAML or JSON, to one `.rsp` binary packet. Conversion between the three source forms is lossless at the level of the [data model](#one-data-model-three-spellings) and is implemented; the packet compiler is not yet. Source comments and formatting are not preserved; reconstructing a payload alone does not reconstruct the original signed envelope.

### Packet layout

1. **Payload:** the skill as a CBOR map ([RFC 8949](https://www.rfc-editor.org/rfc/rfc8949)) in deterministic encoding, so the same normalized skill produces the same payload bytes. Field names are intended to become small integers; the key table and normalization rules are not assigned yet.
2. **Signatures:** the payload is wrapped in a COSE_Sign structure ([RFC 9052](https://www.rfc-editor.org/rfc/rfc9052)), which holds several signatures over the same bytes: the author's, then the library's. Algorithm: EdDSA with Ed25519.
3. **Models:** never embedded. A `model` entry gives a name, format, size and SHA-256 hash; robots fetch it separately if they can use it.

**Hash boundaries:** the library's `sha256` identifies the complete stored `.rsp` packet, including its COSE envelope and signatures. Adding a library signature changes that packet hash even if the payload is unchanged. Author submission hashes therefore cannot be assumed to equal the final listed packet hash. v0.2 must define the exact COSE protected headers, signature inputs, countersigning workflow and whether a separate payload hash is needed. A packet hash is not a substitute for signature verification.

**Size targets:** a packet without models **should** be under 16 KB. The open-bottle example's roughly 2 KB target remains unverified until real motion data and an encoder exist.

### YAML form

The same skill in YAML, abbreviated (full file: [`examples/skills/open-bottle-with-opener.yaml`](../examples/skills/open-bottle-with-opener.yaml)). Field names follow the [data model mapping](#mapping-to-the-data-model):

```yaml
rs: "0.2"
skill: open-bottle-with-opener
version: 1.0.0
class: RS 2.1.2
tags: [object:bottle, tool:bottle-opener, body:two-hands, domain:kitchen]
needs: [ArmMotion x2, GripperMotion x2, Grasping, ForceSensing, Camera]
uses:
  grasp-object: {id: 0192f3a4-9a2b-7c3d-8e4f-5a6b7c8d9e01, version: ^1.0}
pre: [upright(bottle), capped(bottle), reachable(opener)]
effect: [not capped(bottle)]
plan:
  sequence:
    - use: {skill: grasp-object, target: bottle.neck, hand: left}
    - position: {what: opener.lip, to: bottle.cap.rim, motion: approach}
    - retry: {times: 3, do: [{rotate: {what: opener, about: opener.lip, by: 25 deg}}]}
```

The [JSON Schema](../src/robot_skills/skill.schema.json) and [Python validator](../docs/validator.md) implement the `rs-authoring-v2` profile, which accepts `rs 0.1` and `rs 0.2` sources in all three forms. The validator checks selected semantics, references, units and numeric data, but does not resolve dependencies or verify signatures. The placeholder bottle example remains intentionally invalid.

## Open questions for v0.2

These are being answered in seven pull requests, in order: data model and grammar; plan rules, predicates and object types; motion maths; capability matching and body calls; test-scene format; packet and signing; and the acceptance examples (ironing, bottle, open-container).

- [x] **Executable format:** complete grammar for skills and robot profiles, one normalized data model shared by `.rsk`, YAML and JSON, version ranges with `^`, `uses` tables that call skills by global ID, and `requires-ext` for mandatory extensions. Valid fixtures and round-trip tests are in `tests/`.
- [x] **Execution semantics:** ticks with running, success and failure; built-in failure reasons; abort checked first on every tick across the whole call stack; unknown answers take the cautious side; `within` time limits; retry, cancellation and halting; no shared hands in `parallel` ([How a plan runs](#how-a-plan-runs)).
- [x] **Motion interoperability:** exact DMP, ProMP, spline and force equations and constants, quaternion orientation, little-endian data layout, validity checks, a reference evaluator and golden files with conformance tolerances ([Motion layer](#motion-layer)).
- [x] **Capability matching:** count-aware SRDL inference, needs implied by the plan's hands, verbs and force caps, per-branch reports for `select` and `fallback`, called skills checked through the library, and a runtime preflight through the body adapter ([Capability matching](#capability-matching)).
- [ ] **Publication and trust:** fix payload versus envelope hashing, COSE details, key trust and revocation, dependency pinning, and the simulator result required before listing. Define SemVer prerelease ordering and how the database's version columns are kept consistent.
- [x] **Predicates:** a registry of 16 starter predicates, each with arguments, meaning, default tolerance and a simulator ground truth; robots answer true, false or unknown ([Predicates](#predicates)).
- [x] **Object types:** our own short type tree in a versioned registry, with standard parts and frames, linked to Wikidata IDs as each is checked ([Object types](#object-types)). Still to do: fill in the Wikidata IDs.
- [ ] **Simulator tests:** a standard test-scene format so the library's re-test is repeatable. MuJoCo scene files are the likely base.
- [x] **Body adapter interface:** ten non-blocking calls defined in C, with a Delphi unit and a Python reference, and the capabilities and body calls behind each action verb ([Body adapter](#body-adapter)).
- [ ] **CBOR key table:** fix the integer key for every field.
- [ ] **Reasonable Human data:** add sourced pinch and fingertip values, replace the twist diameter scaling with small-cap measurements, and replace the EN 1005-3 15th-percentile push, pull and grip values with adult means. Decide whether older-adult and child-safe profiles are needed.
- [ ] **Translations of VDI 2860 terms:** on hold until the expected new edition of VDI 2860 is published (possibly February 2027). Then confirm the English verb names against its terms and list each German term beside its English verb. Until then the English names are provisional.

## References

- [VDI 2860:1990-05, Montage- und Handhabungstechnik; Handhabungsfunktionen, Handhabungseinrichtungen; Begriffe, Definitionen, Symbole](https://www.dinmedia.de/en/technical-rule/vdi-2860/847032) (withdrawn; German only)
- [KnowRob SRDL tutorial](https://knowrob.org/srdl2_tutorial)
- [The RoboEarth language](https://ai.uni-bremen.de/papers/tenorth12roboearth.pdf), Tenorth et al.
- Ijspeert, Nakanishi, Hoffmann, Pastor and Schaal, "Dynamical Movement Primitives: Learning Attractor Models for Motor Behaviors", Neural Computation 25(2), 2013
- Ude, Nemec, Petrič and Morimoto, "Orientation in Cartesian space dynamic movement primitives", IEEE ICRA 2014
- Paraschos, Daniel, Peters and Neumann, "Probabilistic Movement Primitives", NeurIPS 2013
- [RFC 8949, CBOR](https://www.rfc-editor.org/rfc/rfc8949) and [RFC 9052, COSE](https://www.rfc-editor.org/rfc/rfc9052)
- [Prior art and storage options](../docs/prior-art.md)
- [Library database design](../docs/library-database.md): how the open library stores, ranks and retrieves skills
