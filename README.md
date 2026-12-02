# Robot Skills (RS)

An open, platform-independent format for packaging humanoid robot skills, such as opening a bottle or ironing a shirt, as compact, signed, nestable packets.

> **Status:** working draft (v0.2 in progress). Everything here is open for discussion. Please open an issue with comments, questions or ideas.

This repository contains a design specification, illustrative examples, a PostgreSQL library prototype and a Python reader, writer and validator for RS sources in `.rsk`, YAML and JSON. There is no packet compiler or robot runtime yet. The bottle examples contain placeholder keys and weights and intentionally fail validation. No example is an executable skill; packet sizes below are targets rather than measurements.

**Safety:** robot safety remains the robot manufacturer's responsibility. RS describes skills; it does not replace manufacturer safety controls or certify safe execution. See [Safety scope and manufacturer responsibility](spec/rs-spec-v0.2.md#safety-scope-and-manufacturer-responsibility).

## The idea

A skill should be something you can hand from one robot to another, like a recipe:

- **Portable.** A skill describes *what* to do and *where things move relative to objects*, not the joint angles of one robot. Each robot maps it onto its own body.
- **Compact.** A typical skill packet is a few kilobytes. Movements are stored as small mathematical motion primitives, not recordings.
- **Nestable.** A skill can call other skills, so "iron a shirt" can reuse "grasp an object" and "lay a garment flat".
- **Learnable.** A robot downloads a skill, tries it, adapts it to its own tools and keeps what it learns. Improvements can be published back as *variants*.
- **Trustworthy.** Every skill carries provenance (author, dates, origin, tests) and is signed by its author and, once tested, by the library.
- **Open to everyone.** Skills can be written by hand or recorded from a person using everyday equipment (camera, microphone), tested in simulation and shared through an open library.

## What a skill looks like

```text
rs 0.2

skill open-bottle-with-opener 1.0.0 {
  id      0192f3a4-7c1e-7b2a-9d4e-5a1f6c3b8e20   # global ID (UUID v7), same for all versions
  title   "Open a capped bottle with a bottle opener"
  class   RS 2.1.2                        # Changing quantity > Divide > Detach a part
  tags    object:bottle tool:bottle-opener body:two-hands domain:kitchen
  needs   ArmMotion x2, GripperMotion x2, Grasping, ForceSensing, Camera
  uses    { grasp-object  0192f3a4-9a2b-7c3d-8e4f-5a6b7c8d9e01  ^1.0 }

  pre     upright(bottle), capped(bottle), reachable(opener)
  effect  not capped(bottle)
  success not capped(bottle) and upright(bottle) within 30 s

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
  ...
}
```

The full example is in [`examples/skills/`](examples/skills/).

## Repository layout

| Path | Contents |
| --- | --- |
| [`spec/rs-spec-v0.2.md`](spec/rs-spec-v0.2.md) | The specification, v0.2 working draft (master copy) |
| [`spec/rs-spec-v0.1.md`](spec/rs-spec-v0.1.md) | The v0.1 draft, kept for history |
| [`docs/prior-art.md`](docs/prior-art.md) | Survey of existing systems and storage options, and why RS is designed this way |
| [`examples/skills/`](examples/skills/) | Example skills in RS text and YAML form |
| [`examples/robots/`](examples/robots/) | Example robot capability profiles |
| [`profiles/`](profiles/) | Reference profiles skills cite, starting with the [Reasonable Human](profiles/rs-rh.yaml) force and torque values |
| [`docs/library-database.md`](docs/library-database.md) | Design of the open skill library: global IDs, fast lookup, ratings, usage and comments |
| [`library/`](library/) | SQL schema, example queries and sample data for the library (PostgreSQL) |
| [`src/robot_skills/`](src/robot_skills/) | Python `.rsk` reader and writer, validator, motion evaluator, capability matcher, CLI and packaged JSON Schemas |
| [`include/rs_body.h`](include/rs_body.h) | The body adapter interface in C: the ten calls a robot maker implements |
| [`bindings/delphi/`](bindings/delphi/) | Delphi translation of the body adapter interface |
| [`docs/validator.md`](docs/validator.md) | Installation, supported profile, read/write API and future Delphi/C boundary |
| [`docs/reasonable-human.md`](docs/reasonable-human.md) | Findings behind the Reasonable Human profile: existing standards and strength data |
| [`tests/`](tests/) | Reader, writer and validator tests, and synthetic valid source fixtures |

## Key design choices

- **Grammar:** a small text language (`.rsk`), with YAML and JSON accepted as alternatives. All three read into one data model, which compiles to a binary packet (`.rsp`).
- **Dependencies:** a skill lists the skills it calls, by global ID and version range (`^1.2`), in a `uses` block.
- **Binary packet:** deterministic CBOR ([RFC 8949](https://www.rfc-editor.org/rfc/rfc8949)), signed with COSE ([RFC 9052](https://www.rfc-editor.org/rfc/rfc9052)) and Ed25519.
- **Action words:** based on the handling functions of VDI 2860 (storing, changing quantity, moving, securing, checking), plus a few RS additions.
- **Robot capabilities:** based on RoboEarth's Semantic Robot Description Language (SRDL).
- **Classification:** open-ended `RS` class codes (like a library catalogue) plus searchable tags.
- **Global IDs:** every skill has a UUID v7 that travels with it; every published version also has a content hash.
- **Open library:** a relational database ranks skills by measured success rate, how many robots use them, and ratings, with comments on each version.

## Roadmap

1. ~~Survey prior art and storage options~~ ([docs/prior-art.md](docs/prior-art.md))
2. ~~Core spec v0.1~~ ([spec/rs-spec-v0.1.md](spec/rs-spec-v0.1.md)); v0.2 in progress ([spec/rs-spec-v0.2.md](spec/rs-spec-v0.2.md))
3. Worked examples: ironing a shirt (nested skills) and a locally adapted variant
4. Tooling plan: record a person, generate a skill, test it in a simulator, publish it to an open library, and a 3D viewer

### Toward v0.2

v0.2's goal is a complete format: any skill can be parsed, validated, compiled to a signed packet and verified. Running skills in a simulator (MuJoCo) follows in v0.3. The [v0.2 checklist](spec/rs-spec-v0.2.md#open-questions-for-v02) tracks the work. Done so far: the complete `.rsk` grammar, one data model for `.rsk`, YAML and JSON, version ranges and `uses` dependency tables, with a [Python reader, writer and validator](docs/validator.md). Also done: how a plan runs, the predicate and object type registries, exact motion maths with a reference evaluator and golden files, two-stage capability matching, and the body adapter interface in C, Delphi and Python. Still to come: the test-scene format, the packet format and signing, and the ironing example.

Python is the initial reference toolchain. The plain-data read/write API and structured CLI diagnostics allow a later Delphi interface, potentially through a C ABI, without a second implementation of the rules. The bottle examples are explanatory rather than demonstrated motions.

## Contributing

Ideas, reviews and criticism are very welcome, from people and from AI assistants alike. See [CONTRIBUTING.md](CONTRIBUTING.md).

## Licence

- The specification, examples and tools in this repository are licensed under the [Apache License 2.0](LICENSE).
- Skills published to the RS library default to [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). Authors may choose [CC0](https://creativecommons.org/publicdomain/zero/1.0/) instead.
