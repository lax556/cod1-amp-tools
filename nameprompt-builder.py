"""Build the optional server-only CoD1 name prompt from the installed stock callback.

This helper runs inside the AMP instance during pre-start. It never modifies a
stock PK3; the generated archive is owned by this template.
"""

import argparse
import hashlib
import os
from pathlib import Path
import re
import tempfile
import zipfile

CALLBACK = "maps/mp/gametypes/_callbacksetup.gsc"
PROMPT = "maps/mp/gametypes/_amp_nameprompt.gsc"
MOD_NAME = "zz_amp_nameprompt_svr_.pk3"
STOCK_CALLBACK_SHA256 = "6b953004ca179316cafd1f5160d6bcb7ade5ebbe7908d5c1c7ad45b4ef6fc306"
HOOK = b"\tself thread maps\\mp\\gametypes\\_amp_nameprompt::onConnect();\r\n"
GSC = r'''
// AMP optional name prompt for the original Call of Duty 1.5 server.
onConnect()
{
    self endon("disconnect");
    self waittill("begin");
    wait 3;

    if (!isDefined(self.name) || !isDefaultName(self.name))
        return;

    grace = getCvarInt("scr_amp_nameGrace");
    if (grace < 15)
        grace = 60;

    while (grace > 0 && getCvarInt("scr_amp_requireName") && isDefaultName(self.name))
    {
        self iprintlnbold("Choose a custom player name");
        self iprintln("Multiplayer Options > Player Name, or open the console and type /name YourName");
        wait 5;
        grace -= 5;
    }

    if (!getCvarInt("scr_amp_requireName") || !isDefaultName(self.name))
        return;

    reminder = 0;
    while (getCvarInt("scr_amp_requireName") && isDefaultName(self.name))
    {
        // Use the stock gametype's team selection handler to enter spectator mode.
        if (isDefined(game["menu_team"]) && self.sessionteam != "spectator")
            self notify("menuresponse", game["menu_team"], "spectator");
        if (reminder <= 0)
        {
            self iprintlnbold("Choose a custom player name to join a team");
            self iprintln("Open the console and type /name YourName");
            reminder = 5;
        }
        wait 0.25;
        reminder -= 0.25;
    }
    if (isDefined(game["menu_team"]))
        self openMenu(game["menu_team"]);
    self iprintln("Thank you for choosing a custom player name.");
}

isDefaultName(name)
{
    return name == "Unknown Soldier" || name == "unknown soldier" || name == "UnknownSoldier" || name == "unknownsoldier" || name == "Unnamed Soldier" || name == "unnamed soldier" || name == "UnnamedSoldier" || name == "unnamedsoldier" || name == "";
}
'''.strip() + "\n"


def callback_entry(archive):
    """Find the case-insensitive callback used by the engine."""
    return next((n for n in archive.namelist() if n.lower() == CALLBACK), None)


def verify_managed_archive(path):
    """Avoid replacing or removing an unrelated archive with the same name."""
    if path.exists():
        with zipfile.ZipFile(path) as archive:
            if PROMPT not in archive.namelist() or CALLBACK not in archive.namelist():
                raise RuntimeError(f"{path.name} is not an AMP name-prompt archive")
            if b"AMP optional name prompt" not in archive.read(PROMPT):
                raise RuntimeError(f"{path.name} contains an unrecognized name-prompt script")


def validate_mod(base_dir, mod_name, name_prompt_enabled):
    """Validate a selected fs_game directory before handing it to the engine."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", mod_name):
        raise RuntimeError("Mod directory must contain only letters, numbers, underscores or hyphens.")
    if mod_name == "main":
        return

    mod_dir = base_dir / mod_name
    if not mod_dir.is_dir() or mod_dir.is_symlink():
        raise RuntimeError(f"Upload the selected mod into {mod_dir.name} before starting the server.")
    if (mod_dir / "amp.cfg").exists():
        raise RuntimeError("The selected mod contains amp.cfg; AMP's configuration must come from main/amp.cfg.")
    if name_prompt_enabled and (mod_dir / CALLBACK).exists():
        raise RuntimeError("The selected mod overrides the player callback; disable the name prompt or integrate the mods manually.")
    for path in mod_dir.glob("*.pk3"):
        with zipfile.ZipFile(path) as archive:
            if any(n.lower() == "amp.cfg" for n in archive.namelist()):
                raise RuntimeError(f"{path.name} contains amp.cfg and would override AMP's configuration.")
            if name_prompt_enabled and callback_entry(archive) is not None:
                raise RuntimeError(f"{path.name} overrides the player callback; disable the name prompt or integrate the mods manually.")

    # CoD 1.5 searches the selected fs_game directory for the native module.
    # Content-only mods can reuse the original stock module through this link.
    module = mod_dir / "game.mp.i386.so"
    stock_module = base_dir / "main" / module.name
    if module.is_symlink():
        if module.resolve() != stock_module.resolve():
            raise RuntimeError("The selected mod has an unexpected game module symlink.")
    elif not module.exists():
        if not stock_module.is_file():
            raise RuntimeError("The original Linux game module is missing; run the AMP update.")
        module.symlink_to("../main/game.mp.i386.so")
        print(f"Linked the stock Linux game module into {mod_name}.")
    elif not module.is_file():
        raise RuntimeError("The selected mod's game module is not a regular file.")


def build(main_dir, enabled):
    destination = main_dir / MOD_NAME
    verify_managed_archive(destination)
    if not enabled:
        if destination.exists():
            destination.unlink()
            print("AMP name prompt disabled; removed its generated archive.")
        else:
            print("AMP name prompt disabled.")
        return

    source = None
    for path in sorted(main_dir.glob("*.pk3"), key=lambda p: p.name.lower()):
        if path == destination:
            continue
        with zipfile.ZipFile(path) as archive:
            entry = callback_entry(archive)
            if entry is None:
                continue
            if not re.fullmatch(r"pak[0-9ab]\.pk3", path.name, re.IGNORECASE):
                raise RuntimeError(f"{path.name} also overrides the player callback; disable the name prompt or integrate the mods manually.")
            source = archive.read(entry)

    if (main_dir / CALLBACK).exists():
        raise RuntimeError("A loose player callback already exists; disable the name prompt or integrate the mods manually.")
    if source is None or hashlib.sha256(source).hexdigest() != STOCK_CALLBACK_SHA256:
        raise RuntimeError("The installed 1.5 callback differs from the supported stock version.")

    pattern = rb"(?m)^CodeCallback_PlayerConnect\s*\(\s*\)\s*\{\r?\n"
    callback, count = re.subn(pattern, lambda match: match.group(0) + HOOK, source)
    if count != 1:
        raise RuntimeError("Could not locate a unique player connection callback.")

    # The patched stock game script exists only on the server. The _svr_
    # filename convention is recognized by the original 1.5 client.
    fd, temp_name = tempfile.mkstemp(prefix=".amp-nameprompt-", suffix=".tmp", dir=main_dir)
    os.close(fd)
    try:
        with zipfile.ZipFile(temp_name, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr(CALLBACK, callback)
            archive.writestr(PROMPT, GSC)
        os.chmod(temp_name, 0o644)
        os.replace(temp_name, destination)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)

    print(f"AMP name prompt enabled: {destination.name}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base_directory", type=Path)
    parser.add_argument("enabled", choices=("0", "1"))
    parser.add_argument("mod_directory", nargs="?", default="main")
    args = parser.parse_args()
    validate_mod(args.base_directory, args.mod_directory, args.enabled == "1")
    build(args.base_directory / "main", args.enabled == "1")
