def _subtext_load_engine():
    import sys

    # The JSON request follows the source on this same stream.
    stream = sys.stdin.buffer.raw
    size = int(stream.readline())
    source = bytearray()
    while len(source) < size:
        chunk = stream.read(size - len(source))
        if not chunk:
            raise EOFError("Incomplete Subtext engine source")
        source.extend(chunk)
    exec(compile(bytes(source), "<subtext-engine>", "exec"), globals())


_subtext_load_engine()
