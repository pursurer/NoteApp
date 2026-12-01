# Class 12 - Secrets and least privilege (NotesApp flaws #12, #6, #13 closed)

**Student:** HAOJIE SONG (2023905496)

```text
SECRETS + LEAST PRIVILEGE — NotesApp flaws #12, #6, #13 closed

  Find:   git show 9f1e9fe:web/config.py  -> DB password: notesapp_pg_pw_2024  (deleted on 9 Sept)
          git grep (today)                -> 4 lines in 3 files
          docker compose exec web id      -> uid=0(root) gid=0(root) groups=0(root)
          /app/config.env                 -> -rw-rw-rw-

  Fix:    3 new secrets in .env (not in Git), ${...} in docker-compose.yml, no default in app.py
          ALTER USER on the database
          Dockerfile: USER notesapp, log 0640, no config.env, no backup
          docker-compose.yml: no docker.sock, no /host

  Closed: old DB password                 -> FATAL: password authentication failed for user "notesapp"
          id                              -> uid=999(notesapp) gid=999(notesapp) groups=999(notesapp)
          config.env, backups, docker.sock, /host -> No such file or directory (4 times)

  Still works: alice sees grades [x]  teacher saves a grade [x]  admin ping [x]
```

More proof on the same running app:

- `touch /app/newfile` -> `Permission denied`; `/var/log/notesapp/app.log` is `-rw-r-----`.
- A teacher token signed with my committed Class 7 `JWT_SECRET`: HTTP 200 before, `unauthorized` (401) after.
- An admin session cookie forged with the old session key is sent back to `/login`.
- `app.py` stops with `KeyError` if any of the three secrets is missing.
- `git check-ignore -v .env` -> `.gitignore:13:.env`; `git status --short` does not list `.env`.
- 57 tests pass, on the existing database and on a fresh install.

## Differences from the lab text

1. **Mounts.** My clone had already dropped `docker.sock` and `.:/host` in an earlier class, so "before" they were
   missing there. I saw both in the teacher's starter: `srw-rw---- 1 root root … /var/run/docker.sock`, and
   `/host` listed the whole project. I only listed them.
2. **`volumes:` under `web` stays.** In this clone it holds only the two key volumes (Class 3 AES key, Class 4 HMAC key).
   They are not in `docker-compose.yml` as values, and their values did not change. The Dockerfile gives the two mount points to `notesapp`,
   mode 0700. On an existing install the old key files belong to root, so they need one `chown`, see the
   [README](../README.md#keys-and-tests).
3. **`git grep`** for the three old secrets prints nothing outside `reports/`. The hits are the Class 6 and Class 7
   findings and this one, which must name the dead secrets. `web/test_jwt.py` now uses a neutral weak secret.

The other Class 12 doors were already closed in this clone: no `5432` port, and port 8080 listens on `127.0.0.1` only.

Source: [Class 12 lab - Change the locks, take back the keys](https://kristenpire.github.io/epita-security-labs/class12/secrets-permissions-docker/).
