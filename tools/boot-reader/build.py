"""Assemble the boot-menu RAM reader with Ghidra's NDS32 SLEIGH assembler.

Run with a Python that has pyghidra and GHIDRA_INSTALL_DIR set:

    python tools/boot-reader/build.py            # rewrite reader.bin
    python tools/boot-reader/build.py --check    # compare with reader.bin

The source keeps GNU as syntax. This script understands the subset it uses:
labels, ``.text``, ``.globl``, ``.align``, ``.asciz``, ``hi20()``/``lo12()``
and branch targets given as labels. Every instruction is encoded in its
32-bit form so that pass one can assign addresses.
"""

import argparse
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCE = HERE / "um982_ram_reader.S"
IMAGE = HERE / "reader.bin"
ORIGIN = 0x200000
LANGUAGE = "NDS32:LE:32:default"


def parse(text: str) -> list[tuple[str, str]]:
    """Return (kind, value) items: label, insn, align or bytes."""
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.DOTALL)
    items: list[tuple[str, str]] = []
    for raw in text.splitlines():
        line = raw.strip()
        while (match := re.match(r"([A-Za-z_]\w*):\s*", line)) is not None:
            items.append(("label", match.group(1)))
            line = line[match.end() :]
        if not line or line.startswith((".text", ".globl")):
            continue
        if line.startswith(".align"):
            items.append(("align", line.split()[1]))
        elif line.startswith(".asciz"):
            literal = line.split(None, 1)[1]
            items.append(("bytes", literal))
        elif line.startswith("."):
            raise ValueError(f"unsupported directive: {line}")
        else:
            items.append(("insn", line.replace("$", "")))
    return items


def _string(literal: str) -> bytes:
    body = literal.strip()
    if not (body.startswith('"') and body.endswith('"')):
        raise ValueError(f"bad string literal: {literal}")
    return body[1:-1].encode("ascii").decode("unicode_escape").encode("latin1") + b"\0"


def layout(items: list[tuple[str, str]]) -> dict[str, int]:
    labels: dict[str, int] = {}
    address = ORIGIN
    for kind, value in items:
        if kind == "label":
            labels[value] = address
        elif kind == "insn":
            address += 4
        elif kind == "align":
            address += -address % (1 << int(value))
        else:
            address += len(_string(value))
    return labels


def resolve(line: str, labels: dict[str, int]) -> str:
    def relocation(match: re.Match[str]) -> str:
        value = labels[match.group(2)]
        return hex(value >> 12 if match.group(1) == "hi20" else value & 0xFFF)

    line = re.sub(r"\b(hi20|lo12)\(([A-Za-z_]\w*)\)", relocation, line)
    # Ghidra names the 32-bit ``andi rt, ra, 0xff`` encoding ``zeb``.
    line = re.sub(r"^andi (\w+), (\w+), (?:0xff|255)$", r"zeb \1, \2", line)
    mnemonic, _, operands = line.partition(" ")
    operands = re.sub(
        r"\b[A-Za-z_]\w*\b",
        lambda match: hex(labels[match.group(0)])
        if match.group(0) in labels
        else match.group(0),
        operands,
    )
    return f"{mnemonic} {operands}".strip()


def assemble(text: str) -> bytes:
    import pyghidra

    pyghidra.start()
    from ghidra.app.plugin.assembler import Assemblers
    from ghidra.program.model.lang import LanguageID
    from ghidra.program.util import DefaultLanguageService

    language = DefaultLanguageService.getLanguageService().getLanguage(
        LanguageID(LANGUAGE)
    )
    assembler = Assemblers.getAssembler(language)
    space = language.getAddressFactory().getDefaultAddressSpace()
    items = parse(text)
    labels = layout(items)
    image = bytearray()
    for kind, value in items:
        address = ORIGIN + len(image)
        if kind == "insn":
            line = resolve(value, labels)
            encodings = set()
            for result in assembler.resolveLine(space.getAddress(address), line):
                if not hasattr(result, "getInstruction"):
                    continue
                for candidate in result.getInstruction().possibleVals():
                    encoding = bytes(byte & 0xFF for byte in candidate)
                    if len(encoding) == 4:
                        encodings.add(encoding)
            if len(encodings) != 1:
                raise ValueError(f"{address:#x} {line!r}: {len(encodings)} encodings")
            # NDS32 instruction words are big-endian in memory.
            image += encodings.pop()
        elif kind == "align":
            image += bytes(-address % (1 << int(value)))
        elif kind == "bytes":
            image += _string(value)
    return bytes(image)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="compare, do not write")
    args = parser.parse_args()
    image = assemble(SOURCE.read_text(encoding="ascii"))
    if args.check:
        shipped = IMAGE.read_bytes()
        print("reader.bin matches" if shipped == image else "reader.bin differs")
        return 0 if shipped == image else 1
    IMAGE.write_bytes(image)
    print(f"wrote {IMAGE} ({len(image)} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
