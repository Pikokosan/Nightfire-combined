"""Build the single-file field-module image (field_main.mpy's source), or
with --audio-dir the audio box's (audio_main.mpy's).

Concatenates the board's firmware and the shared module code into one file,
with the imports between them removed, so the board loads one .mpy. Every
file lands in one namespace: the build stops if two files define the same
top-level function or class.
"""

from __future__ import print_function

import argparse
import ast
import io
import os
import re


# In bundle order: a file may only use names from files above it.
BUNDLE_FILES = (
    "nfcp.py",
    "module_ota.py",
    "nrf_module_common.py",
    "adc_scaling.py",
    "field_measurement.py",
    "analog_mux74hc4051.py",
    "shift_register74hc595.py",
    "lcd1602_i2c.py",
    "mesh.py",
    "module_link.py",
    "module_script.py",
    "module_lcd.py",
    "field_config.py",
    "field_store.py",
    "field_hw.py",
    "field_outputs.py",
    "field_resistance.py",
    "field_main.py",
)
# The audio box's own files (audio_box/main/) and the shared ones (main/).
AUDIO_OWN_FILES = ("player_link.py", "audio_main.py")
AUDIO_BUNDLE_FILES = (
    "nfcp.py",
    "module_ota.py",
    "nrf_module_common.py",
    "mesh.py",
    "module_link.py",
) + AUDIO_OWN_FILES
LOCAL_MODULES = set(name[:-3] for name in BUNDLE_FILES + AUDIO_OWN_FILES)

# The app looks for this in the compiled file before it sends one to an audio
# box: an audio_main.mpy without it needs the other files next to it.
AUDIO_MARKER = "nightfire-audio-bundle"

# Same name on purpose: field_main.get_default_unique_id() wraps the shared
# one, which the bundle reaches as nrf_module_common.get_default_unique_id
# (bound before field_main.py redefines the bare name).
ALLOWED_DUPLICATES = {"get_default_unique_id"}

# nfcp.py's packet builders are for the PC and the bridge; a module only
# parses packets and builds its replies.
NFCP_BUILDERS_NOT_BUNDLED = {
    "_encode_fire_mask",
    "build_broadcast",
    "build_arm_broadcast",
    "build_disarm_broadcast",
    "build_discover_broadcast",
    "build_keepalive_broadcast",
    "build_group_fire",
    "build_unique_fire",
    "build_unique_command",
    "build_arm_unique",
    "build_disarm_unique",
    "build_set_group",
    "build_set_unique",
    "build_set_network",
    "build_set_radio_channel",
    "build_continuity_request",
    "build_resistance_request",
    "build_output_status_request",
    "build_set_resistance_calibration",
    "build_ping",
    "build_info_request",
    "build_ota_update_begin",
    "build_ota_update_write",
    "build_ota_update_end",
    "build_ota_update_abort",
    "build_ota_update_reboot",
    "build_script_clear",
    "build_script_load",
    "build_time_sync_broadcast",
    "build_script_start_broadcast",
    "build_script_start",
    "build_script_stop_broadcast",
    "build_script_stop",
    "build_script_heartbeat_broadcast",
    "build_script_heartbeat",
    "build_script_step",
    "build_continuity_response",
}

# The audio box broadcasts SHOW_TIME, so it needs this one.
AUDIO_NFCP_BUILDERS = {"build_broadcast"}

# module_ota and nrf_module_common are used as `module.name(...)`, so the
# bundle gives each an object holding its functions.
MODULE_SHIMS = {
    "module_ota.py": ("module_ota", (
        "begin", "write", "end", "abort", "reboot", "poll_timeout")),
    "nrf_module_common.py": ("nrf_module_common", (
        "valid_radio_channel", "get_default_unique_id", "send_with_cca",
        "LfrcCalibrator")),
    "player_link.py": ("player_link", ("UartPlayer",)),
}

# The LCD driver is optional on other boards; the bundle always has it.
OPTIONAL_IMPORTS = {
    "module_lcd.py": [
        "try:\n    from lcd1602_i2c import I2cLcd1602\nexcept Exception:\n    I2cLcd1602 = None\n",
    ],
}

IMPORT_LINE = re.compile(r"^(?:import (\w+)\s*$|from (\w+) import )")


def read_text(path):
    with io.open(path, "r", encoding="utf-8") as source:
        return source.read()


def remove_exact(text, value, source_name):
    if value not in text:
        raise RuntimeError("Expected import was not found in %s: %r" % (source_name, value))
    return text.replace(value, "", 1)


def strip_class_methods(text, names):
    output = []
    skipping = False
    for line in text.splitlines(True):
        if line.startswith("    def "):
            method_name = line[8:].split("(", 1)[0]
            skipping = method_name in names
        elif skipping and line and line[0] not in " \t\r\n":
            skipping = False
        if not skipping:
            output.append(line)
    return "".join(output)


def strip_local_imports(text, source_name):
    """Remove top-level imports of bundled files, including multi-line
    `from x import (...)`. Fails on an indented one, which it can't remove
    safely."""
    output = []
    lines = iter(text.splitlines(True))
    for line in lines:
        match = IMPORT_LINE.match(line)
        module = match and (match.group(1) or match.group(2))
        if module in LOCAL_MODULES:
            if line.rstrip().endswith("("):
                for continued in lines:
                    if continued.strip().startswith(")"):
                        break
            continue
        stripped = IMPORT_LINE.match(line.lstrip())
        inner = stripped and (stripped.group(1) or stripped.group(2))
        if inner in LOCAL_MODULES and line[:1] in (" ", "\t"):
            raise RuntimeError("Indented import of %s in %s" % (inner, source_name))
        output.append(line)
    return "".join(output)


def top_level_definitions(text):
    tree = ast.parse(text)
    return [node.name for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.ClassDef))]


def check_clashes(parts):
    seen = {}
    clashes = []
    for name, text in parts:
        for definition in top_level_definitions(text):
            if definition in seen and definition not in ALLOWED_DUPLICATES:
                clashes.append("%s: %s and %s" % (definition, seen[definition], name))
            seen.setdefault(definition, name)
    if clashes:
        raise RuntimeError("Top-level names clash in the bundle:\n  " + "\n  ".join(clashes))


def prepare(main_dir, name, builders=()):
    text = read_text(os.path.join(main_dir, name))
    for value in OPTIONAL_IMPORTS.get(name, ()):
        text = remove_exact(text, value, name)
    if name == "nfcp.py":
        text = strip_class_methods(text, NFCP_BUILDERS_NOT_BUNDLED.difference(builders))
    text = strip_local_imports(text, name)
    if name in MODULE_SHIMS:
        shim, functions = MODULE_SHIMS[name]
        holder = "_Bundled_" + shim
        text += "\nclass %s:\n    pass\n\n%s = %s()\n" % (holder, shim, holder)
        for function in functions:
            text += "%s.%s = %s\n" % (shim, function, function)
    return text


def build_bundle(main_dir):
    parts = [(name, prepare(main_dir, name)) for name in BUNDLE_FILES]
    check_clashes(parts)
    texts = ["# Generated compact field-module image. Do not edit.\n"]
    texts += [text for _name, text in parts]
    return "\n\n".join(texts)


def build_audio_bundle(main_dir, audio_dir):
    """The audio box's firmware as one file, so an update over the air swaps
    all of it at once: never half old, half new."""
    parts = [(name, prepare(audio_dir if name in AUDIO_OWN_FILES else main_dir, name,
                            AUDIO_NFCP_BUILDERS))
             for name in AUDIO_BUNDLE_FILES]
    check_clashes(parts)
    texts = ["# Generated compact audio box image. Do not edit.\n"]
    texts += [text for _name, text in parts]
    texts.append('BUNDLE_NAME = "%s"\n' % AUDIO_MARKER)
    return "\n\n".join(texts)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--main-dir", required=True)
    parser.add_argument("--audio-dir", help="audio_box/main: build the audio box's image")
    parser.add_argument("--output", required=True)
    args = parser.parse_args()

    if args.audio_dir:
        bundle = build_audio_bundle(os.path.abspath(args.main_dir), os.path.abspath(args.audio_dir))
    else:
        bundle = build_bundle(os.path.abspath(args.main_dir))
    with io.open(args.output, "w", encoding="utf-8", newline="\n") as output:
        output.write(bundle)
    print("Built %s (%d bytes)" % (args.output, len(bundle.encode("utf-8"))))


if __name__ == "__main__":
    main()
