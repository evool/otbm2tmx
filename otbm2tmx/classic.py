"""Identify classic DAT/SPR pairs and apply OpenTibia File Interface options."""

import ntpath
import re
from dataclasses import dataclass, replace
from pathlib import Path

from .binary import FormatError, Reader


# DAT/SPR pairs from Object Builder and the extended Mixlort registry.
SIGNATURES = (
    (710, 0x3DFF4B2A, 0x3DFF4AEB),
    (730, 0x411A6233, 0x411A6279),
    (740, 0x41BF619C, 0x41B9EA86),
    (750, 0x42F81973, 0x42F81949),
    (755, 0x437B2B8F, 0x434F9CDE),
    (760, 0x439D5A33, 0x439852BE),
    (770, 0x439D5A33, 0x439852BE),
    (780, 0x44CE4743, 0x44CE4206),
    (790, 0x457D854E, 0x457957C8),
    (792, 0x459E7B73, 0x45880FE8),
    (800, 0x467FD7E6, 0x467F9E74),
    (810, 0x475D3747, 0x475D0B01),
    (811, 0x47F60E37, 0x47EBB9B2),
    (820, 0x486905AA, 0x4868ECC9),
    (830, 0x48DA1FB6, 0x48C8E712),
    (840, 0x493D607A, 0x493D4E7C),
    (841, 0x49B7CC19, 0x49B140EA),
    (842, 0x49C233C9, 0x49B140EA),
    (850, 0x4A49C5EB, 0x4A44FD4E),
    (850, 0x4A4CC0DC, 0x4A44FD4E),
    (850, 0x4AE97492, 0x4ACB5230),
    (852, 0x4A4CC0DC, 0x4A44FD4E),
    (853, 0x4AE97492, 0x4ACB5230),
    (854, 0x4B1E2CAA, 0x4B1E2C87),
    (854, 0x4B0D46A9, 0x4B0D3AFF),
    (854, 0x4B28B89E, 0x4B1E2C87),
    (855, 0x4B98FF53, 0x4B913871),
    (860, 0x4C28B721, 0x4C220594),
    (860, 0x4C2C7993, 0x4C220594),
    (861, 0x4C6A4CBC, 0x4C63F145),
    (862, 0x4C973450, 0x4C63F145),
    (870, 0x4CFE22C5, 0x4CFD078A),
    (871, 0x4D41979E, 0x4D3D65D0),
    (872, 0x4DAD1A1A, 0x4DAD1A32),
    (900, 0x4DBAA20B, 0x4DAD1A32),
    (910, 0x4E12DAFF, 0x4E12DB27),
    (920, 0x4E807C08, 0x4E807C23),
    (940, 0x4EE71DE5, 0x4EE71E06),
    (944, 0x4F0EEFBB, 0x4F0EEFEF),
    (944, 0x4F105168, 0x4F1051D7),
    (944, 0x4F16C0D7, 0x4F1051D7),
    (944, 0x4F3131CF, 0x4F3131F6),
    (946, 0x4F6B341F, 0x4F5DCEF7),  # RME also accepts this DAT revision.
    (946, 0x4F75B7AB, 0x4F5DCEF7),
    (950, 0x4F75B7AB, 0x4F75B7CD),
    (952, 0x4F857F6C, 0x4F857F8E),
    (953, 0x4FA11252, 0x4FA11282),
    (954, 0x4FD5956B, 0x4FD595B7),
    (960, 0x4FFA74CC, 0x4FFA74F9),
    (961, 0x50226F9D, 0x50226FBD),
    (963, 0x503CB933, 0x503CB954),
    (970, 0x5072A490, 0x5072A567),
    (980, 0x50C70674, 0x50C70753),
    (981, 0x50D1C5B6, 0x50D1C685),
    (982, 0x512CAD09, 0x512CAD68),
    (983, 0x51407B67, 0x51407BC7),
    (985, 0x51641A1B, 0x51641A84),
    (986, 0x5170E904, 0x5170E96F),
    (1010, 0x51E3F8C3, 0x51E3F8E9),
    (1020, 0x5236F129, 0x5236F14F),
    (1021, 0x526A5068, 0x526A5090),
    (1030, 0x52A59036, 0x52A5905F),
    (1031, 0x52AED581, 0x52AED5A7),
    (1032, 0x52D8D0A9, 0x52D8D0CE),
    (1034, 0x52E74AB5, 0x52E74ADA),
    (1035, 0x52FDFC2C, 0x52FDFC54),
    (1036, 0x53159C7E, 0x53159CA9),
    (1037, 0x531EA82E, 0x531EA856),
    (1038, 0x5333C199, 0x5333C1C3),
    (1039, 0x535A50AD, 0x535A50D5),
    (1040, 0x5379984D, 0x53799876),
    (1041, 0x5383504E, 0x53835077),
    (1050, 0x53B6460E, 0x53B64639),
    (1051, 0x53C8CC17, 0x53C8CC3F),
    (1052, 0x53E898BD, 0x53E898E5),
    (1053, 0x53FAD76E, 0x53FAD799),
    (1054, 0x540D3A47, 0x540D3A73),
    (1055, 0x54128727, 0x54128755),
    (1056, 0x542143B0, 0x542143DE),
    (1057, 0x542535F9, 0x54253627),
    (1058, 0x542D12E7, 0x542D1315),
    (1059, 0x5434084B, 0x54340879),
    (1060, 0x5448D9C7, 0x5448DA10),
    (1061, 0x5448D9C7, 0x5448DA10),
    (1062, 0x54622638, 0x54622667),
    (1063, 0x546B502A, 0x546B505E),
    (1064, 0x547F05BE, 0x547F0632),
    (1070, 0x5481BB97, 0x5481BC06),
    (1071, 0x0000334F, 0x548E9EFE),
    (1072, 0x00003729, 0x54B37B99),
    (1073, 0x0000374D, 0x54BC95AE),
    (1074, 0x0000375E, 0x54C5FAB2),
    (1075, 0x00003775, 0x54D85085),
    (1076, 0x000037DF, 0x54F03CE9),
    (1077, 0x000038DE, 0x5525213D),
    (1090, 0x00003F26, 0x565EE171),
    (1091, 0x00003F81, 0x56BC8198),
    (1092, 0x00004086, 0x570742B8),
    (1093, 0x000040FF, 0x57161DEA),
    (1093, 0x0000413F, 0x5726E657),
    (1094, 0x000041E5, 0x57459D43),
    (1095, 0x000041F3, 0x575A84BD),
    (1098, 0x000042A3, 0x57BBD603),
    (1099, 0x00004347, 0x57FF106B),
)


@dataclass(frozen=True, slots=True)
class ClassicProfile:
    version: int
    extended: bool
    transparency: bool = False
    frame_durations: bool = False
    frame_groups: bool = False

    @property
    def sprite_id(self) -> str:
        return "I" if self.extended else "H"

    @property
    def sprite_count(self) -> str:
        return "I" if self.extended else "H"

    @property
    def pattern_z(self) -> bool:
        return self.version >= 755


STANDARD_860 = ClassicProfile(860, False)
STANDARD_860_PAIRS = {(dat, spr) for version, dat, spr in SIGNATURES if version == 860}


def parse_version(value: str) -> int:
    if re.fullmatch(r"[0-9]{3,4}", value):
        version = int(value)
    elif match := re.fullmatch(r"([0-9]{1,2})\.([0-9]{1,2})", value):
        version = 100 * int(match[1]) + int(match[2].ljust(2, "0"))
    else:
        raise ValueError("use a client version such as 8.60 or 860")
    if not 710 <= version <= 1099:
        raise ValueError("classic client version must be between 7.10 and 10.99")
    return version


def signature(path: Path) -> int:
    with path.open("rb") as stream:
        return Reader(stream.read(4), str(path)).u32()


def select_profile(
    dat: Path, spr: Path, version: int | None, options: dict[str, str],
) -> tuple[ClassicProfile, bool]:
    signatures = signature(dat), signature(spr)
    if version is None:
        candidates = sorted({v for v, d, s in SIGNATURES if (d, s) == signatures})
        if len(candidates) != 1:
            detail = (f"matches {', '.join(map(str, candidates))}" if candidates
                      else "has no registered profile")
            raise FormatError(
                f"{dat} and {spr}: DAT 0x{signatures[0]:08x} / SPR 0x{signatures[1]:08x} "
                f"{detail}. Select the correct layout with --client-version."
            )
        version = candidates[0]
    profile = ClassicProfile(
        version, extended=version >= 960, frame_durations=version >= 1050,
        frame_groups=version >= 1057,
    )
    overrides = {}
    for field in ("extended", "transparency", "frame_durations", "frame_groups"):
        key = field.replace("_", "-")
        if key not in options:
            continue
        value = options[key].casefold()
        if value not in ("true", "false"):
            raise FormatError(f"Tibia OTFI: expected true or false for {key}, got {value!r}")
        overrides[field] = value == "true"
    profile = replace(profile, **overrides)
    for key, standard in (("sprite-size", "32"), ("sprite-data-size", "4096")):
        if options.get(key, standard) != standard:
            raise FormatError(f"Tibia OTFI: unsupported {key} {options[key]!r}; expected {standard}")
    return profile, profile == STANDARD_860 and signatures in STANDARD_860_PAIRS


def read_otfi(path: Path) -> dict[str, str]:
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except UnicodeError as exc:
        raise FormatError(f"{path}: expected a UTF-8 OTFI file") from exc
    entries = {}
    for line in lines:
        content = line.partition("#")[0].partition("//")[0].strip()
        if not content or content.casefold() in ("datfile", "datfile:"):
            continue
        key, separator, value = content.partition(":")
        if separator:
            entries[key.strip().casefold()] = value.strip().strip("\"'")
    return entries


def asset_filename(directory: Path, filename: str) -> Path:
    if not filename or ntpath.basename(filename) != filename or filename in (".", "..") or "\0" in filename:
        raise FormatError(f"{directory}: expected a local asset filename, got {filename!r}")
    return directory / filename
