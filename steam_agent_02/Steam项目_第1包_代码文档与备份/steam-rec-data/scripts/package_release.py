"""Create an audited source/data ZIP, omitting machine dependencies and demo caches."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import zipfile


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', required=True)
    parser.add_argument('--original', required=True)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    output = Path(args.output).resolve()
    if output.exists():
        raise SystemExit('Output already exists; select a new archive name')
    entries = []
    for current, directories, files in os.walk(root):
        relative = Path(current).relative_to(root)
        directories[:] = sorted(d for d in directories if d not in
                                {'.deps', '.venv', '__pycache__', '.git'}
                                and not (relative == Path('.') and d == '.cache'))
        for name in sorted(files):
            if name.endswith(('.pyc', '.tmp', '-wal', '-shm')):
                continue
            source = Path(current) / name
            entries.append((source, 'steam-rec-data/' + source.relative_to(root).as_posix()))
    original = Path(args.original)
    entries.append((original, 'original/steam-rec-data-v0.1.zip'))
    manifest = []
    with zipfile.ZipFile(output, 'x', compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for source, target in entries:
            data = source.read_bytes()
            archive.writestr(target, data)
            manifest.append(dict(path=target, bytes=len(data), sha256=hashlib.sha256(data).hexdigest()))
        archive.writestr('MANIFEST.json', json.dumps(manifest, ensure_ascii=False, indent=2))
    with zipfile.ZipFile(output) as archive:
        assert archive.testzip() is None, 'CRC validation failed'
        assert len(archive.namelist()) == len(manifest) + 1
        for entry in manifest:
            data = archive.read(entry['path'])
            assert len(data) == entry['bytes']
            assert hashlib.sha256(data).hexdigest() == entry['sha256'], entry['path']
    digest = hashlib.sha256(output.read_bytes()).hexdigest()
    output.with_suffix('.zip.sha256').write_text(f'{digest}  {output.name}\n', encoding='utf-8')
    print(json.dumps(dict(archive=str(output), files=len(manifest), bytes=output.stat().st_size,
                         sha256=digest, verification='CRC and every file SHA-256 passed'), ensure_ascii=True))


if __name__ == '__main__':
    main()
