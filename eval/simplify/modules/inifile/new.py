"""Reads and writes small settings files: [section], key = value, # comments, and lines continued by indenting."""
import os

WORDS = {"yes": True, "true": True, "on": True, "1": True, "no": False, "false": False, "off": False, "0": False}


class ParseError(Exception):
    def __init__(self, line, message):
        super().__init__("line %d: %s" % (line, message))
        self.line = line


def loads(text):
    result, current, last_key = {}, None, None
    for number, raw in enumerate(text.split("\n"), 1):
        stripped = raw.strip()
        if not stripped:
            last_key = None
        elif stripped[0] in "#;":
            continue
        elif raw[0] in " \t":
            if last_key is None:
                raise ParseError(number, "nothing to continue")
            current[last_key] += "\n" + stripped
        elif stripped[0] == "[":
            if stripped[-1] != "]":
                raise ParseError(number, "section without ]")
            name = stripped[1:-1].strip()
            if not name:
                raise ParseError(number, "section without a name")
            current, last_key = result.setdefault(name, {}), None
        elif "=" not in stripped:
            raise ParseError(number, "expected key = value")
        elif current is None:
            raise ParseError(number, "key outside of a section")
        else:
            key, _, value = stripped.partition("=")
            last_key = key.strip().lower()
            current[last_key] = value.strip()
    return result


def load(path):
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as handle:
        return loads(handle.read())


def dumps(data):
    blocks = []
    for section, values in data.items():
        lines = ["[" + section + "]"]
        for key, value in values.items():
            lines.append(key + " = " + str(value).replace("\n", "\n    "))
        blocks.append("\n".join(lines) + "\n")
    return "\n".join(blocks)


def save(path, data):
    text = dumps(data)
    with open(path + ".tmp", "w", encoding="utf-8") as handle:
        handle.write(text)
    os.replace(path + ".tmp", path)
    return len(text)


def get_bool(data, section, key, default=False):
    if key not in data.get(section, {}):
        return default
    value = data[section][key]
    if value.lower() not in WORDS:
        raise ValueError("%s.%s is not yes or no: %r" % (section, key, value))
    return WORDS[value.lower()]
