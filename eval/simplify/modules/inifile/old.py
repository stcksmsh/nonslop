"""Reads and writes small settings files: [section], key = value, # comments, and lines continued by indenting."""
import os


class ParseError(Exception):
    def __init__(self, line, message):
        Exception.__init__(self, "line %d: %s" % (line, message))
        self.line = line


def loads(text):
    result = {}
    current = None
    last_key = None
    number = 0
    for raw in text.split("\n"):
        number = number + 1
        line = raw.rstrip()
        stripped = line.strip()
        if stripped == "":
            last_key = None
            continue
        if stripped[0] == "#" or stripped[0] == ";":
            continue
        if line[0] == " " or line[0] == "\t":
            if last_key is None:
                raise ParseError(number, "nothing to continue")
            result[current][last_key] = result[current][last_key] + "\n" + stripped
            continue
        if stripped[0] == "[":
            if stripped[-1] != "]":
                raise ParseError(number, "section without ]")
            name = stripped[1:-1].strip()
            if name == "":
                raise ParseError(number, "section without a name")
            if name not in result:
                result[name] = {}
            current = name
            last_key = None
            continue
        if "=" not in stripped:
            raise ParseError(number, "expected key = value")
        if current is None:
            raise ParseError(number, "key outside of a section")
        position = stripped.index("=")
        key = stripped[:position].strip().lower()
        value = stripped[position + 1:].strip()
        result[current][key] = value
        last_key = key
    return result


def load(path):
    if not os.path.exists(path):
        return {}
    handle = open(path, encoding="utf-8")
    try:
        text = handle.read()
    finally:
        handle.close()
    return loads(text)


def dumps(data):
    out = ""
    first = True
    for section in data:
        if not first:
            out = out + "\n"
        first = False
        out = out + "[" + section + "]\n"
        for key in data[section]:
            value = str(data[section][key])
            lines = value.split("\n")
            out = out + key + " = " + lines[0] + "\n"
            for extra in lines[1:]:
                out = out + "    " + extra + "\n"
    return out


def save(path, data):
    text = dumps(data)
    temporary = path + ".tmp"
    handle = open(temporary, "w", encoding="utf-8")
    try:
        handle.write(text)
    finally:
        handle.close()
    os.replace(temporary, path)
    return len(text)


def get_bool(data, section, key, default=False):
    if section not in data:
        return default
    if key not in data[section]:
        return default
    value = data[section][key].lower()
    if value == "yes" or value == "true" or value == "on" or value == "1":
        return True
    if value == "no" or value == "false" or value == "off" or value == "0":
        return False
    raise ValueError("%s.%s is not yes or no: %r" % (section, key, data[section][key]))
