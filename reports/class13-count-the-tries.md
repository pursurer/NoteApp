# Class 13 - Count the tries (NotesApp flaw #9, no limit on wrong passwords, closed)

**Student:** HAOJIE SONG (2023905496)

```text
COUNT THE TRIES — NotesApp flaw #9 closed

  Attack:   one door, many keys   (admin, 200 words from crack/wordlist.txt)
              before: FOUND: admin / admin123      Answers: {200: 198, 302: 2}
            one key, many doors   (admin123, 16 usernames, 200 tries)
              before: FOUND: admin / admin123      Answers: {200: 187, 302: 13}

  Fix:      web/login_limiter.py (new), checked in login() before the password is looked at
            per account: 5 wrong tries, then wait      (300 s sliding window)
            per address: 20 wrong tries, then wait     (300 s sliding window)
            over a limit -> 429 Too Many Requests + Retry-After, and the password is not checked

  Closed:   one door, many keys:   FOUND: nothing      Answers: {200: 5, 429: 195}
            one key, many doors:   Answers: {200: 20, 302: 2, 429: 178}
                                   (first guess admin/admin123 lands before any counter can act)

  The price: Eve sends 5 wrong passwords for prof.turing -> the real teacher gets 429 for 300 s.
             prof.hopper, another account, still logs in (302).

  Still works: alice, prof.turing, prof.hopper and admin log in with the right password [x]  71 tests pass [x]
```

## What changed

`login()` in [`web/app.py`](../web/app.py) now does three extra things, all using
[`web/login_limiter.py`](../web/login_limiter.py):

1. **Before the password is looked at**, `LIMITER.seconds_to_wait(username, address)`. If it is above 0 the answer is
   `429` with a `Retry-After` header and the same login page. The database and Argon2 are not touched, so a refused
   guess is cheap for the server, and a correct password sent during the wait does not log in. Otherwise the attacker
   could keep guessing and read the answer from the status code.
2. **After a wrong password**, `LIMITER.record_failure(username, address)`. Unknown usernames are counted too, so
   `429` does not tell Eve which accounts exist.
3. **After a right password**, `LIMITER.record_success(username)` clears that account's count. The address count stays.

The limits are two sliding windows of 300 seconds held in memory: **5** wrong passwords per account and **20** per
address. The wait ends when the oldest counted failure leaves the window, so it is temporary. The username is
lower-cased and trimmed before counting, so `Admin` and ` admin ` are the same door. The table holds at most 10 000 keys,
so a flood of random usernames cannot fill the memory.

The address is `request.remote_addr`. `X-Real-IP` (set by `nginx/nginx.conf`) is read only when
`NOTESAPP_TRUST_X_REAL_IP=1`; otherwise any client could write a new address in each request and never reach the limit.

## Why two counters

| Attack | Per-account counter | Per-address counter |
|---|---|---|
| One door, many keys (200 passwords for `admin`) | stops it after 5 | stops it after 20 |
| One key, many doors (`admin123` on 16 accounts) | never reaches 5 on a single account | stops it after 20 |
| Many addresses, one account | stops it after 5 | sees only a few per address |

## The price

Count-and-wait is not free. Eve cannot read a password this way, but she can **lock a teacher out**: five wrong
passwords for `prof.turing` and the real teacher gets `429` too (proof in `after.txt`). The fix keeps this small on
purpose: the wait is 300 seconds, not forever, only that one account is closed, and the right password clears the count
after the wait. A permanent lock, or an address-free count that needs an administrator, would hand Eve a bigger lever.
What remains is the usual trade-off: a short, repeatable nuisance for the real user, against unlimited guessing.

## Differences from the lab text

1. The Class 13 lab page is not on the teacher's site yet (the index lists classes up to 12), so I followed the four
   steps on page 12 of the Class 13 slides: attack, count per account, count per address, prove it. The numbers
   `5 wrong tries, then wait` and `{200: 5, 429: 195}` come from that page. The address limit of 20 is my choice.
2. In the second attack the first guess is already right (`admin` is the first username in the list), so one `302`
   comes through before any counter can act. A counter limits how many guesses an address gets; it cannot make a weak
   password strong. `admin123` still needs to be changed.
3. The counters are in the memory of the one Flask process (this app runs a single process). They are cleared when the
   container restarts, and with several worker processes each one would count on its own. A shared store (the
   database or Redis) would be the next step for that.

## Proof

- Real HTTP from the check script (loopback addresses only) against the running app, before and after:
  `NoteApp-过程资料/session13/evidence/before.txt` and `after.txt` (not in Git).
- `web/test_login_limiter.py`: 7 tests of the counter with a fake clock (five then wait, the wait ends, case and spaces,
  one key many doors, success clears the account only, bounded table) and 7 through `/login` (the sixth wrong try gives
  `429`, `Retry-After`, a right password is refused during the wait, another account still logs in, 20 wrong tries on
  many accounts give `429`, unknown usernames count, `X-Real-IP` is ignored unless trusted).
- Run: `docker compose exec -T -e NOTESAPP_RUN_APP_TESTS=1 web python runtime.py python -m unittest test_comment_encryption test_csv_integrity test_key_config test_password_storage test_jwt test_csrf test_login_limiter -v`
  -> `Ran 71 tests ... OK`.

Source: slides *Class 13 - Nobody is counting*, page 12 "Lab: Count the tries" (Teams meeting, 2 December 2026).
