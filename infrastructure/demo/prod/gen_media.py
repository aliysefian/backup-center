import os, random, tarfile, gzip, io, subprocess, pathlib
random.seed(7)
media = pathlib.Path("/var/www/application/media")
for d in ("covers", "uploads/2026/11", "docs/نسخه-پشتیبان", "empty-dir"):
    (media / d).mkdir(parents=True, exist_ok=True)
for i in range(1, 61):
    (media / "covers" / f"cover_{i:03d}.jpg").write_bytes(b"\xff\xd8\xff\xe0" + random.randbytes(random.randint(20_000, 400_000)))
for i in range(1, 9):
    (media / "uploads/2026/11" / f"upload ({i}).bin").write_bytes(random.randbytes(random.randint(100_000, 1_500_000)))
(media / "docs/نسخه-پشتیبان" / "کتاب-۱.pdf").write_bytes(b"%PDF-1.4\n" + random.randbytes(30_000))
(media / "docs/résumé ünï.txt").write_text("unicode filename test\n")
os.symlink("covers/cover_001.jpg", media / "link-inside.jpg")     # safe symlink
os.symlink("/etc/passwd", media / "link-escape")                    # unsafe symlink (never followed)
bk = pathlib.Path("/var/backups/application")
for n in range(1, 4):
    with tarfile.open(bk / f"app-files-2026110{n}.tar.gz", "w:gz") as tf:
        for k in range(5):
            data = random.randbytes(40_000)
            ti = tarfile.TarInfo(f"data/file{k}.bin"); ti.size = len(data); tf.addfile(ti, io.BytesIO(data))
(bk / "notes.sql.gz").write_bytes(gzip.compress(b"-- legacy dump\nselect 1;\n" * 200))
subprocess.run("gosu postgres pg_dump -Fc -d bookdb_new -f /tmp/legacy.dump && mv /tmp/legacy.dump /var/backups/application/legacy-bookdb_new.dump", shell=True, check=True)
