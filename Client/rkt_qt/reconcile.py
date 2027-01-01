"""Toolkit-independent incremental keyed-list operations.
Positions in each operation refer to the list *after* preceding operations.
Only real changes are emitted; identities are never based on a visible row number.
"""

def plan(old, new, key):
    wanted = [key(x) for x in new]
    current = list(old)
    if len(set(wanted)) != len(wanted) or len({key(x) for x in current}) != len(current):
        raise ValueError('Duplicate model identity')
    keep = set(wanted)
    for i in range(len(current) - 1, -1, -1):
        if key(current[i]) not in keep:
            yield 'remove', i, None
            current.pop(i)
    for i, record in enumerate(new):
        if i >= len(current) or key(current[i]) != key(record):
            at = next((j for j in range(i + 1, len(current)) if key(current[j]) == key(record)), None)
            if at is None:
                yield 'insert', i, record
                current.insert(i, record)
                continue
            yield 'move', at, i
            current.insert(i, current.pop(at))
        if current[i] != record:
            yield 'change', i, record
            current[i] = record
