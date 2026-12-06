"""Shared readers for the little-endian OTB and OTBM formats."""

import struct
from dataclasses import dataclass, field
from pathlib import Path


class FormatError(ValueError):
    """An input is corrupt or uses a format this converter cannot read."""


class Reader:
    def __init__(self, data: bytes, source: str, offset: int = 0):
        self.data = data
        self.source = source
        self.offset = offset

    def __bool__(self):
        return self.offset < len(self.data)

    def error(self, detail: str) -> FormatError:
        return FormatError(f"{self.source} at offset 0x{self.offset:x}: {detail}")

    def require(self, size: int):
        if self.offset + size > len(self.data):
            raise self.error(f"truncated data (expected {size} bytes)")

    def read(self, size: int) -> bytes:
        self.require(size)
        start = self.offset
        self.offset += size
        return self.data[start:self.offset]

    def skip(self, size: int):
        self.require(size)
        self.offset += size

    def unpack(self, layout: str) -> tuple:
        size = struct.calcsize("<" + layout)
        self.require(size)
        fields = struct.unpack_from("<" + layout, self.data, self.offset)
        self.offset += size
        return fields

    def u8(self) -> int:
        self.require(1)
        self.offset += 1
        return self.data[self.offset - 1]

    def u16(self) -> int:
        return self.unpack("H")[0]

    def u32(self) -> int:
        return self.unpack("I")[0]

    def string(self, *, long: bool = False) -> str:
        data = self.read(self.u32() if long else self.u16())
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError:
            return data.decode("latin-1")

    def finish(self):
        if self:
            raise self.error("unexpected trailing data")


ESCAPE, START, END = 0xFD, 0xFE, 0xFF


@dataclass(slots=True)
class Node:
    kind: int
    data: bytes
    offset: int
    children: list["Node"] = field(default_factory=list)

    def reader(self, path: Path, context: str = "") -> Reader:
        source = f"{path}, node {self.kind} at 0x{self.offset:x}"
        if context:
            source += f" ({context})"
        return Reader(self.data, source)


def read_tree(path: Path, identifier: bytes) -> Node:
    reader = Reader(path.read_bytes(), str(path))
    if reader.read(4) not in (b"\0" * 4, identifier):
        raise reader.error(f"invalid {identifier.decode()} signature")

    def read_node(depth: int) -> Node:
        if depth > 64:
            raise reader.error("node nesting exceeds 64 levels")
        offset = reader.offset
        if reader.u8() != START:
            raise reader.error("expected a node start marker")
        payload = bytearray()
        while True:
            reader.require(1)
            marker = reader.data[reader.offset]
            if marker in (START, END):
                break
            reader.offset += 1
            payload.append(reader.u8() if marker == ESCAPE else marker)
        if not payload:
            raise reader.error("missing node type")

        node = Node(payload[0], bytes(payload[1:]), offset)
        while True:
            reader.require(1)
            if reader.data[reader.offset] != START:
                break
            node.children.append(read_node(depth + 1))
        if reader.u8() != END:
            raise reader.error("expected a node end marker")
        return node

    root = read_node(1)
    reader.finish()
    return root
