"""Isolated, size-bounded PyYAML 6.0.3 decoder for the reviewed CPython 3.11 wheel."""
import json
from pathlib import Path
import re
import sys


def decode(raw, yaml):
    class BoundedLoader(yaml.SafeLoader):
        depth = 0
        nodes = 0

        def compose_node(self, parent, index):
            event = self.peek_event()
            if event.anchor is not None or getattr(event, "tag", None) is not None:
                raise ValueError("UNSUPPORTED_YAML_CONSTRUCT")
            self.nodes += 1
            self.depth += 1
            try:
                if self.depth > 32 or self.nodes > 16384:
                    raise ValueError("YAML_COMPLEXITY_LIMIT")
                node = super().compose_node(parent, index)
                if node.tag not in allowed_tags:
                    raise ValueError("UNSUPPORTED_YAML_CONSTRUCT")
                return node
            finally:
                self.depth -= 1

        def construct_mapping(self, node, deep=False):
            fields = {}
            for key_node, value_node in node.value:
                if key_node.tag != "tag:yaml.org,2002:str":
                    raise ValueError("INVALID_YAML_FIELD")
                key = self.construct_object(key_node, deep=deep)
                if key in fields:
                    raise ValueError("DUPLICATE_YAML_FIELD")
                fields[key] = self.construct_object(value_node, deep=deep)
            return fields

    # Preserve Boltz strings such as the chain ID "ON" or SMILES "NO".
    # A JSON-form YAML document uses true/false for booleans.
    BoundedLoader.yaml_implicit_resolvers = {
        char: [(tag, rule) for tag, rule in rules if tag != "tag:yaml.org,2002:bool"]
        for char, rules in yaml.SafeLoader.yaml_implicit_resolvers.items()
    }
    BoundedLoader.add_implicit_resolver("tag:yaml.org,2002:bool", re.compile("^(?:true|false)$", re.I), list("tTfF"))
    allowed_tags = {"tag:yaml.org,2002:" + name for name in ("str", "int", "float", "bool", "null", "map", "seq")}
    return yaml.load(raw.decode("utf-8-sig"), Loader=BoundedLoader)


def main():
    if len(sys.argv) != 2 or sys.version_info[:2] != (3, 11):
        return 2
    directory = Path(sys.argv[1]).resolve(strict=True)
    sys.path.insert(0, str(directory))
    import yaml
    if yaml.__version__ != "6.0.3" or not Path(yaml.__file__).resolve().is_relative_to(directory):
        return 2
    raw = sys.stdin.buffer.read(1024 * 1024 + 1)
    try:
        if not raw or len(raw) > 1024 * 1024:
            raise ValueError("YAML_SIZE_LIMIT")
        document = decode(raw, yaml)
        receipt = json.dumps({"decoder_version": 1, "document": document}, ensure_ascii=True, allow_nan=False,
                             separators=(",", ":")).encode("ascii")
        sys.stdout.buffer.write(receipt)
    except (ValueError, OverflowError, yaml.YAMLError, RecursionError) as exc:
        error = str(exc)
        code = error if re.fullmatch("[A-Z_]{3,80}", error) else "INVALID_BOLTZ_YAML"
        sys.stdout.buffer.write(json.dumps({"error": code}).encode("ascii"))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
