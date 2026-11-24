"""Read selected PDBx/mmCIF categories without importing a GPU or chemistry runtime."""
import re


_BARE = re.compile(r'\S+')
_SPACE = re.compile(r'\s*')
_NULL = {'.', '?'}


def _tokens(text):
    """CIF 1.1 whitespace, quoted strings, comments and column-one text fields."""
    lines = iter(text.splitlines())
    for line in lines:
        if line.startswith(';'):
            parts = [line[1:]]
            for inner in lines:
                if inner.startswith(';'):
                    if inner[1:].strip() and not inner[1:].lstrip().startswith('#'):
                        raise ValueError('INVALID_CIF_TEXT_TERMINATOR')
                    break
                parts.append(inner)
            else:
                raise ValueError('UNTERMINATED_CIF_TEXT')
            yield '\n'.join(parts), True
            continue
        pos = 0
        while pos < len(line):
            pos = _SPACE.match(line, pos).end()
            if pos == len(line) or line[pos] == '#':
                break
            if line[pos] in {"'", '"'}:
                quote, start = line[pos], pos + 1
                end = line.find(quote, start)
                while end >= 0 and end + 1 < len(line) and not line[end + 1].isspace():
                    end = line.find(quote, end + 1)
                if end < 0:
                    raise ValueError('UNTERMINATED_CIF_QUOTE')
                yield line[start:end], True
                pos = end + 1
            else:
                match = _BARE.match(line, pos)
                word = match.group()
                yield ('' if word in _NULL else word), False
                pos = match.end()


def _control(token):
    if token is None or token[1]:
        return False
    value = token[0].lower()
    return value.startswith(('_', 'data_', 'save_')) or value in {'loop_', 'stop_', 'global_'}


def read_categories(data, selected):
    """Return rows keyed by lower-case category/field. Reject malformed loops and multiple blocks."""
    if not isinstance(data, bytes) or not 0 < len(data) <= 32 * 1024 ** 2:
        raise ValueError('EXPERIMENTAL_STRUCTURE_SIZE_INVALID')
    stream = iter(_tokens(data.decode('utf-8-sig')))
    block = next(stream, None)
    if block is None or block[1] or not block[0].lower().startswith('data_'):
        raise ValueError('PDBX_DATA_BLOCK_REQUIRED')
    tables, singles = {}, {}
    token = next(stream, None)
    while token is not None:
        key = token[0].lower()
        if not token[1] and key == 'loop_':
            tags = []
            token = next(stream, None)
            while token is not None and not token[1] and token[0].startswith('_'):
                tags.append(token[0].lower().split('.', 1))
                token = next(stream, None)
            if not tags or any(len(tag) != 2 or tag[0] != tags[0][0] for tag in tags):
                raise ValueError('INVALID_PDBX_LOOP_COLUMNS')
            category = tags[0][0][1:]
            fields = [tag[1] for tag in tags]
            if len(set(fields)) != len(fields):
                raise ValueError('DUPLICATE_PDBX_COLUMN')
            keep = category in selected
            rows = tables.setdefault(category, []) if keep else []
            while token is not None and not _control(token):
                values = [token[0]]
                for _ in fields[1:]:
                    token = next(stream, None)
                    if token is None or _control(token):
                        raise ValueError('INCOMPLETE_PDBX_LOOP_ROW')
                    values.append(token[0])
                if keep:
                    rows.append(dict(zip(fields, values)))
                token = next(stream, None)
            if token == ('stop_', False):
                token = next(stream, None)
            continue
        if not token[1] and key.startswith('_') and '.' in key:
            category, field = key[1:].split('.', 1)
            value = next(stream, None)
            if value is None or _control(value):
                raise ValueError('PDBX_SINGLETON_VALUE_REQUIRED')
            if category in selected:
                row = singles.setdefault(category, {})
                if field in row:
                    raise ValueError('DUPLICATE_PDBX_COLUMN')
                row[field] = value[0]
            token = next(stream, None)
            continue
        raise ValueError('UNSUPPORTED_PDBX_DATA_BLOCK')
    for category, row in singles.items():
        if category in tables:
            raise ValueError('MIXED_PDBX_CATEGORY')
        tables[category] = [row]
    return tables
