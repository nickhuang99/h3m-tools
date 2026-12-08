#!/usr/bin/env python3
"""install.py — put the staged maps into the game, reversibly and with a manifest.

The install is the ONE step that writes the corpus. It is therefore explicit,
counted, and reversible: before a staged file replaces an original, the original is
copied to a backup root OUTSIDE the game directory, and an INDEX.json records every
replacement with both file digests. The --restore flag puts every original back and
verifies the digest, so the state before this run is reachable by one command.

A map is installed only if it is staged AND it differs from its original: a staged
file that is byte-identical is the "no foreign text" case and needs no write (the
corpus-wide count must not be inflated by no-op copies).
"""
import argparse, hashlib, json, os, shutil, sys, time

GAME = '/home/nick/.wine32/drive_c/GOG Games/HoMM 3 Complete/Maps'


def writable(path):
    """The GOG install ships its maps read-only (r--r--r--), so a replacement
    fails with PermissionError unless the owner bit is granted first. The mode is
    the ONLY thing this function changes and it is not restored: an installed map
    is meant to stay replaceable, and the original bytes live in the backup root."""
    try:
        if not os.access(path, os.W_OK):
            os.chmod(path, os.stat(path).st_mode | 0o200)
    except OSError as e:
        print('CHMOD FAILED %s: %s' % (path, e), file=sys.stderr)


def sha(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--manifest', required=True)
    ap.add_argument('--stage', required=True)
    ap.add_argument('--backup', required=True)
    ap.add_argument('--game', default=GAME)
    ap.add_argument('--index', required=True)
    ap.add_argument('--restore', action='store_true')
    a = ap.parse_args()
    idx = json.load(open(a.index)) if os.path.exists(a.index) else {'installed': {}}
    names = [m['name'] for m in json.load(open(a.manifest))]
    if a.restore:
        n = 0
        for name, rec in idx['installed'].items():
            bak = os.path.join(a.backup, name)
            dst = os.path.join(a.game, name)
            if not os.path.exists(bak):
                print('MISSING BACKUP %s' % name, file=sys.stderr)
                continue
            if sha(bak) != rec['orig_sha256']:
                print('BACKUP DIGEST MISMATCH %s' % name, file=sys.stderr)
                continue
            writable(dst)
            shutil.copy2(bak, dst)
            if sha(dst) != rec['orig_sha256']:
                print('RESTORE VERIFY FAILED %s' % name, file=sys.stderr)
                continue
            n += 1
        print(json.dumps({'restored': n}))
        return 0
    os.makedirs(a.backup, exist_ok=True)
    installed = skipped_same = missing = 0
    for name in names:
        stg = os.path.join(a.stage, name)
        src = os.path.join(a.game, name)
        if not os.path.exists(stg):
            missing += 1
            continue
        ssha = sha(stg)
        osha = sha(src)
        if ssha == osha:
            skipped_same += 1
            continue
        bak = os.path.join(a.backup, name)
        os.makedirs(os.path.dirname(bak), exist_ok=True)
        if not os.path.exists(bak):
            shutil.copy2(src, bak)
        else:
            # a second install pass (a corpus already translated once): the backup
            # root holds the TRUE original, so the recorded digest is the BACKUP's,
            # never the bytes currently in the game — otherwise --restore would
            # verify the intermediate state and put THAT back instead of the original.
            osha = sha(bak)
        writable(src)
        shutil.copy2(stg, src)
        if sha(src) != ssha:
            print('INSTALL VERIFY FAILED %s' % name, file=sys.stderr)
            continue
        idx['installed'][name] = {'orig_sha256': osha, 'new_sha256': ssha,
                                 'backup': bak,
                                 'at': time.strftime('%Y-%m-%dT%H:%M:%S')}
        installed += 1
        if installed % 250 == 0:
            json.dump(idx, open(a.index, 'w'), indent=0)
            print('progress installed=%d' % installed, flush=True)
    json.dump(idx, open(a.index, 'w'), indent=0)
    print(json.dumps({'installed': installed, 'unchanged_not_written': skipped_same,
                      'staged_missing': missing, 'index': a.index}))
    return 0


if __name__ == '__main__':
    sys.exit(main())
