#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Camilo Higuita <milo.h@aol.com>
# SPDX-License-Identifier: GPL-3.0-or-later
"""Checks every entry of the repository: its meta.json against schemas/meta.schema.json (the
same rules, without a jsonschema dependency), its files, their sizes, and that each file is
what its type says (a ravving preset document of that type, a stick layout for a pack, a
project for a project). Ids must be unique across the repository.

    python3 tools/validate.py [ENTRY_DIR ...]     # every entry by default; exit 1 on an error

The pull request check runs it; run it before opening one.
"""
import json
import os
import pathlib
import re
import sys
import zipfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
KINDS = {"packs": "pack", "patterns": "pattern", "sounds": "sound", "templates": "template",
         "skins": "skin", "icons": "icons", "soundfonts": "soundfont", "projects": "project",
         "chordsets": "chordset", "rigs": "rig"}
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
VERSION_RE = re.compile(r"^[0-9]+(\.[0-9]+){0,2}$")
FILE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._·-]{0,127}$")
ASSET_FILE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,127}\.(sf2|sf3)$")
# what a soundfont is and where it files in ravving (data/soundfonts.json there): the folder it
# lands in is its family's, the genre and maker are the pickers' filters
FAMILIES = ["KITS", "PERCUSSION", "BASS", "KEYS", "SYNTH", "STRINGS", "ORCHESTRAL", "GUITAR", "VOCAL", "SFX", "GM"]
GENRES = ["HIP HOP · TRAP", "SOUL · R&B", "HOUSE · TECHNO", "BASS · BREAKS", "POP", "ROCK · PUNK", "METAL", "JAZZ · BLUES", "LATIN",
          "WORLD · REGGAE", "FOLK · COUNTRY", "CLASSICAL · CINEMATIC", "AMBIENT · DOWNTEMPO", "GENERAL", "NOVELTY"]
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
STRING_LIMITS = {"name": 64, "about": 240, "author": 64, "license": 64}
PRESET_LIMIT = 256 * 1024
PACK_LIMIT = 8 * 1024 * 1024
PACK_FILES = 400
PROJECT_LIMIT = 64 * 1024 * 1024
PRESET_GROUPS = {"drums", "bass", "lead", "chords", "sampler", "pads"}
# a chord set: seven degrees (or one for all), each a shape of scale steps or semitones, at most
# six notes (ravving's ChordSetLibrary); a rig: pedals of ravving's pedal library, for these sources
CHORD_DEGREES = 7
CHORD_NOTES = 6
RIG_MODES = {"guitar", "voice", "line"}
RIG_GROUPS = {"clean", "drive", "echo", "space"}
RIG_PEDALS = 12
# an icon pack's icons: filled paths in straight lines on a 4-16 cell grid (ravving's IconPacks)
STRAIGHT_LINES = re.compile(r"^[MmLlHhVvZz0-9 .,\-]+$")


def fail(errors, entry, text):
    errors.append(f"{entry}: {text}")


def read_json(path):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def check_meta(meta, entry_dir, errors):
    """The schema's rules."""
    entry = entry_dir.relative_to(ROOT)
    if not isinstance(meta, dict):
        return fail(errors, entry, "meta.json is not an object")
    for key in ("id", "type", "name", "version"):
        if key not in meta:
            fail(errors, entry, f"meta.json lacks {key}")
    allowed = {"id", "type", "name", "about", "author", "version", "license", "tags", "minAppVersion", "files", "asset", "family", "genre", "maker"}
    for key in meta:
        if key not in allowed:
            fail(errors, entry, f"meta.json has an unknown key: {key}")
    if not ID_RE.match(str(meta.get("id", ""))):
        fail(errors, entry, "id must be lower-case letters, digits and dashes (64 at most)")
    if meta.get("id") != entry_dir.name:
        fail(errors, entry, f"id {meta.get('id')!r} is not the folder's name")
    if meta.get("type") != KINDS.get(entry_dir.parent.name):
        fail(errors, entry, f"type {meta.get('type')!r} does not match the folder {entry_dir.parent.name}/")
    for key, limit in STRING_LIMITS.items():
        value = meta.get(key)
        if value is not None and (not isinstance(value, str) or not value.strip() or len(value) > limit):
            fail(errors, entry, f"{key} must be a non-empty string of at most {limit} characters")
    for key in ("version", "minAppVersion"):
        if key in meta and not VERSION_RE.match(str(meta[key])):
            fail(errors, entry, f"{key} must look like 1.2.3")
    tags = meta.get("tags", [])
    if not isinstance(tags, list) or len(tags) > 12 or any(not isinstance(t, str) or len(t) > 32 for t in tags):
        fail(errors, entry, "tags must be a list of at most 12 short strings")
    files = meta.get("files", [])
    if not isinstance(files, list) or len(files) > 8 or any(not isinstance(f, str) or not FILE_RE.match(f) for f in files):
        fail(errors, entry, "files must be a list of at most 8 plain file names")
    if "asset" in meta:
        asset = meta["asset"]
        if not isinstance(asset, dict) or set(asset) != {"release", "file", "size", "sha256"}:
            fail(errors, entry, "asset must hold release, file, size and sha256")
        else:
            if not re.match(r"^[A-Za-z0-9._-]{1,64}$", str(asset["release"])):
                fail(errors, entry, "asset.release must be a release tag")
            if not ASSET_FILE_RE.match(str(asset["file"])):
                fail(errors, entry, "asset.file must be an .sf2 or .sf3 name")
            if not isinstance(asset["size"], int) or asset["size"] < 1:
                fail(errors, entry, "asset.size must be the file's bytes")
            if not SHA_RE.match(str(asset["sha256"])):
                fail(errors, entry, "asset.sha256 must be 64 hex digits")


def preset_document(path, wanted, errors, entry):
    """A ravving preset file of the type wanted."""
    try:
        document = read_json(path)
    except (OSError, ValueError) as error:
        return fail(errors, entry, f"{path.name}: not JSON ({error})")
    if not isinstance(document, dict) or document.get("ravving") != "preset":
        return fail(errors, entry, f"{path.name}: not a ravving preset file")
    if document.get("type") != wanted:
        return fail(errors, entry, f"{path.name}: a {document.get('type')} file, not a {wanted}")
    body = document.get({"pattern": "preset", "sound": "sound", "template": "template", "skin": "skin", "icons": "pack"}[wanted])
    if not isinstance(body, dict) or not body.get("name"):
        fail(errors, entry, f"{path.name}: the {wanted} has no name")
    if wanted == "pattern" and (not isinstance(document.get("library"), str) or not document["library"].endswith("-presets.json")):
        fail(errors, entry, f"{path.name}: a pattern names its library (bass-presets.json)")
    if wanted == "pattern" and not isinstance(body.get("chart"), dict):
        fail(errors, entry, f"{path.name}: a pattern holds a chart")
    if wanted == "sound" and not isinstance(document.get("machine"), str):
        fail(errors, entry, f"{path.name}: a sound names its machine")
    if wanted == "skin" and not isinstance(body.get("machines"), dict):
        fail(errors, entry, f"{path.name}: a skin holds its machines' colours")
    if wanted == "icons" and isinstance(body, dict):
        grid, icons = body.get("grid"), body.get("icons")
        if not isinstance(grid, int) or not 4 <= grid <= 16:
            fail(errors, entry, f"{path.name}: an icon pack's grid is a whole number from 4 to 16")
        if not isinstance(icons, dict) or not icons:
            fail(errors, entry, f"{path.name}: an icon pack holds its icons")
        else:
            for name, d in icons.items():
                if not isinstance(d, str) or not STRAIGHT_LINES.match(d.strip()):
                    fail(errors, entry, f"{path.name}: {name} must be a path in straight lines (M L H V Z)")


def check_shape(shape, where, errors, entry):
    """One chord shape: steps or semitones, whole numbers, at most six notes."""
    keys = [key for key in ("steps", "semitones") if key in shape]
    if len(keys) != 1:
        return fail(errors, entry, f"{where}: a shape is steps or semitones")
    notes = shape[keys[0]]
    if not isinstance(notes, list) or not 2 <= len(notes) <= CHORD_NOTES or any(not isinstance(n, int) or not -24 <= n <= 36 for n in notes):
        fail(errors, entry, f"{where}: {keys[0]} must be 2 to {CHORD_NOTES} whole numbers")


def check_degree(degree, where, errors, entry):
    """A degree: one shape, or its shapes in order (with fit, the first that fits plays)."""
    if not isinstance(degree, dict):
        return fail(errors, entry, f"{where}: a degree is an object")
    if "shapes" in degree:
        shapes = degree["shapes"]
        if not isinstance(shapes, list) or not shapes:
            return fail(errors, entry, f"{where}: shapes is a list")
        for i, shape in enumerate(shapes):
            check_shape(shape if isinstance(shape, dict) else {}, f"{where} shape {i + 1}", errors, entry)
    else:
        check_shape(degree, where, errors, entry)
    if "fit" in degree and not isinstance(degree["fit"], bool):
        fail(errors, entry, f"{where}: fit is true or false")


def check_chordset(path, errors, entry):
    """A chord-set file: a pack's sets (or one set), each whole."""
    try:
        document = read_json(path)
    except (OSError, ValueError) as error:
        return fail(errors, entry, f"{path.name}: not JSON ({error})")
    if not isinstance(document, dict):
        return fail(errors, entry, f"{path.name}: not a chord-set file")
    sets = document.get("sets", [document])
    if not isinstance(sets, list) or not sets:
        return fail(errors, entry, f"{path.name}: holds no set")
    ids = set()
    for chord_set in sets:
        if not isinstance(chord_set, dict):
            fail(errors, entry, f"{path.name}: a set is an object")
            continue
        sid = chord_set.get("id", "")
        where = f"{path.name} {sid or '?'}"
        if not ID_RE.match(str(sid)) or sid in ids:
            fail(errors, entry, f"{where}: each set has an id of its own (lower case, digits, dashes)")
        ids.add(sid)
        if not isinstance(chord_set.get("name"), str) or not chord_set["name"].strip() or len(chord_set["name"]) > 32:
            fail(errors, entry, f"{where}: a set has a name (32 characters at most)")
        if "about" in chord_set and (not isinstance(chord_set["about"], str) or len(chord_set["about"]) > 240):
            fail(errors, entry, f"{where}: about is one line (240 characters at most)")
        if ("all" in chord_set) == ("degrees" in chord_set):
            fail(errors, entry, f"{where}: a set gives all, or its {CHORD_DEGREES} degrees")
        elif "all" in chord_set:
            check_degree(chord_set["all"], f"{where} all", errors, entry)
        elif not isinstance(chord_set["degrees"], list) or len(chord_set["degrees"]) != CHORD_DEGREES:
            fail(errors, entry, f"{where}: degrees lists {CHORD_DEGREES}, I to VII")
        else:
            for i, degree in enumerate(chord_set["degrees"]):
                check_degree(degree, f"{where} degree {i + 1}", errors, entry)


def check_rig(path, errors, entry):
    """A rig file, as ravving keeps a rig of the user's: its name, sources and pedals."""
    try:
        rig = read_json(path)
    except (OSError, ValueError) as error:
        return fail(errors, entry, f"{path.name}: not JSON ({error})")
    if not isinstance(rig, dict):
        return fail(errors, entry, f"{path.name}: not a rig file")
    if not isinstance(rig.get("name"), str) or not rig["name"].strip() or len(rig["name"]) > 32:
        fail(errors, entry, f"{path.name}: a rig has a name (32 characters at most)")
    modes = rig.get("modes", [])
    if not isinstance(modes, list) or any(m not in RIG_MODES for m in modes):
        fail(errors, entry, f"{path.name}: modes are among {', '.join(sorted(RIG_MODES))}")
    if "group" in rig and rig["group"] not in RIG_GROUPS:
        fail(errors, entry, f"{path.name}: group is one of {', '.join(sorted(RIG_GROUPS))}")
    if "level" in rig and (not isinstance(rig["level"], (int, float)) or not -24 <= rig["level"] <= 12):
        fail(errors, entry, f"{path.name}: level is in dB, -24 to 12")
    pedals = rig.get("pedals")
    if not isinstance(pedals, list) or not 1 <= len(pedals) <= RIG_PEDALS:
        return fail(errors, entry, f"{path.name}: a rig has 1 to {RIG_PEDALS} pedals")
    for i, pedal in enumerate(pedals):
        if not isinstance(pedal, dict) or not isinstance(pedal.get("pedal"), str) or not ID_RE.match(pedal["pedal"]):
            fail(errors, entry, f"{path.name} pedal {i + 1}: names a pedal of ravving's library")
            continue
        scenes = pedal.get("scenes", [])
        if not isinstance(scenes, list) or len(scenes) > 4:
            fail(errors, entry, f"{path.name} pedal {i + 1}: at most 4 scenes")
        for knobs in [pedal.get("knobs", {})] + [s.get("knobs", {}) for s in scenes if isinstance(s, dict)]:
            if not isinstance(knobs, dict) or any(not isinstance(k, (int, float)) or not 0 <= k <= 1 for k in knobs.values()):
                fail(errors, entry, f"{path.name} pedal {i + 1}: knobs by name, each 0 to 1")
                break


def check_pack(folder, errors, entry):
    """A stick's layout: ravving/presets/<group>/patterns/*.json and templates/*.json."""
    presets = folder / "presets"
    if not presets.is_dir():
        return fail(errors, entry, "a pack's ravving folder holds presets/")
    count, total = 0, 0
    for path in folder.rglob("*"):
        if path.is_symlink():
            fail(errors, entry, f"{path.relative_to(folder)}: no symlinks")
        if not path.is_file():
            continue
        count += 1
        total += path.stat().st_size
        rel = path.relative_to(presets).parts if presets in path.parents else ()
        if path.suffix != ".json" or not rel:
            fail(errors, entry, f"{path.relative_to(folder)}: only preset .json files under presets/")
            continue
        if rel[0] == "templates" and len(rel) == 2:
            preset_document(path, "template", errors, entry)
        elif rel[0] == "skins" and len(rel) == 2:
            preset_document(path, "skin", errors, entry)
        elif rel[0] == "icons" and len(rel) == 2:
            preset_document(path, "icons", errors, entry)
        elif len(rel) == 3 and rel[1] == "patterns" and rel[0] in PRESET_GROUPS:
            preset_document(path, "pattern", errors, entry)
        elif len(rel) == 3 and rel[1] == "sounds":
            preset_document(path, "sound", errors, entry)
        else:
            fail(errors, entry, f"{path.relative_to(folder)}: not where a stick keeps it (<group>/patterns, <machine>/sounds, templates, skins, icons)")
    if count == 0:
        fail(errors, entry, "the pack is empty")
    if count > PACK_FILES:
        fail(errors, entry, f"the pack holds {count} files; {PACK_FILES} at most")
    if total > PACK_LIMIT:
        fail(errors, entry, f"the pack is {total // 1024} KB; {PACK_LIMIT // 1024 // 1024} MB at most")


def check_files(meta, entry_dir, errors):
    entry = entry_dir.relative_to(ROOT)
    kind = meta.get("type")
    files = meta.get("files", [])
    present = sorted(p.name for p in entry_dir.iterdir() if p.name != "meta.json")
    if kind == "soundfont":
        if "asset" not in meta:
            fail(errors, entry, "a soundfont names its release asset")
        if files or present:
            fail(errors, entry, "a soundfont's file is attached to a release, not committed")
        for key, values in (("family", FAMILIES), ("genre", GENRES)):
            if key not in meta:
                fail(errors, entry, f"a soundfont says its {key}")
            elif meta[key] not in values:
                fail(errors, entry, f"{key} {meta[key]!r} is not one of {', '.join(values)}")
        if not isinstance(meta.get("maker"), str) or not meta["maker"].strip():
            fail(errors, entry, "a soundfont names its maker (the machine or instrument sampled, else the font's author)")
        return
    if "asset" in meta:
        fail(errors, entry, "only a soundfont has an asset")
    for key in ("family", "genre", "maker"):
        if key in meta:
            fail(errors, entry, f"only a soundfont has a {key}")
    if not files:
        return fail(errors, entry, "files names what the entry ships")
    for name in files:
        path = entry_dir / name
        if path.is_symlink() or not path.exists():
            fail(errors, entry, f"{name}: missing (or a symlink)")
            continue
        if kind == "pack":
            if name != "ravving" or not path.is_dir():
                fail(errors, entry, "a pack's files is [\"ravving\"], the folder a stick holds")
            else:
                check_pack(path, errors, entry)
        elif kind in ("pattern", "sound", "template", "skin", "icons"):
            if not path.is_file() or path.suffix != ".json":
                fail(errors, entry, f"{name}: a {kind} is one .json file")
            elif path.stat().st_size > PRESET_LIMIT:
                fail(errors, entry, f"{name}: over {PRESET_LIMIT // 1024} KB")
            else:
                preset_document(path, kind, errors, entry)
        elif kind in ("chordset", "rig"):
            if not path.is_file() or path.suffix != ".json":
                fail(errors, entry, f"{name}: a {kind} is one .json file")
            elif len(files) != 1:
                fail(errors, entry, f"a {kind} entry ships one file")
            elif path.stat().st_size > PRESET_LIMIT:
                fail(errors, entry, f"{name}: over {PRESET_LIMIT // 1024} KB")
            elif kind == "chordset":
                check_chordset(path, errors, entry)
            else:
                check_rig(path, errors, entry)
        elif kind == "project":
            if not path.is_file() or path.suffix not in (".ravv", ".json"):
                fail(errors, entry, f"{name}: a project is a .ravv bundle or a .json file")
            elif path.stat().st_size > PROJECT_LIMIT:
                fail(errors, entry, f"{name}: over {PROJECT_LIMIT // 1024 // 1024} MB")
            elif path.suffix == ".ravv" and not zipfile.is_zipfile(path):
                fail(errors, entry, f"{name}: not a bundle")
    stray = [name for name in present if name not in files]
    if stray:
        fail(errors, entry, f"files not named in meta.json: {', '.join(stray)}")


def entries(paths):
    if paths:
        return [pathlib.Path(p).resolve() for p in paths]
    found = []
    for kind in KINDS:
        folder = ROOT / kind
        if folder.is_dir():
            found.extend(sorted(p for p in folder.iterdir() if p.is_dir()))
    return found


def main(argv):
    errors = []
    ids = {}
    checked = 0
    for entry_dir in entries(argv):
        entry = entry_dir.relative_to(ROOT) if ROOT in entry_dir.parents else entry_dir
        meta_path = entry_dir / "meta.json"
        if not meta_path.is_file():
            fail(errors, entry, "no meta.json")
            continue
        try:
            meta = read_json(meta_path)
        except (OSError, ValueError) as error:
            fail(errors, entry, f"meta.json is not JSON ({error})")
            continue
        check_meta(meta, entry_dir, errors)
        check_files(meta, entry_dir, errors)
        if isinstance(meta, dict) and meta.get("id") in ids:
            fail(errors, entry, f"id {meta['id']!r} is also {ids[meta['id']]}")
        elif isinstance(meta, dict):
            ids[meta.get("id")] = entry
        checked += 1
    for line in errors:
        print(line)
    print(f"{checked} entries, {len(errors)} errors")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
