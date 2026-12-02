"""Class 13: count the tries (flaw #9). Limits on wrong passwords per account and per address."""

import os
import unittest

from login_limiter import LoginLimiter


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class LimiterTests(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.limiter = LoginLimiter(account_max=5, address_max=20, window=300, clock=self.clock)

    def fail(self, username, address, times=1):
        for _ in range(times):
            self.limiter.record_failure(username, address)

    def test_five_wrong_tries_then_wait(self):
        self.fail("prof.turing", "10.0.0.1", 4)
        self.assertEqual(0, self.limiter.seconds_to_wait("prof.turing", "10.0.0.1"))
        self.fail("prof.turing", "10.0.0.1")
        self.assertGreater(self.limiter.seconds_to_wait("prof.turing", "10.0.0.1"), 0)

    def test_wait_is_temporary(self):
        self.fail("prof.turing", "10.0.0.1", 5)
        self.clock.now += 299
        self.assertGreater(self.limiter.seconds_to_wait("prof.turing", "10.0.0.1"), 0)
        self.clock.now += 2
        self.assertEqual(0, self.limiter.seconds_to_wait("prof.turing", "10.0.0.1"))

    def test_other_accounts_are_not_blocked_by_one_account(self):
        self.fail("prof.turing", "10.0.0.1", 5)
        self.assertEqual(0, self.limiter.seconds_to_wait("alice", "10.0.0.2"))

    def test_username_case_and_spaces_do_not_reset_the_count(self):
        self.fail("Admin", "10.0.0.1", 3)
        self.fail(" admin ", "10.0.0.2", 2)
        self.assertGreater(self.limiter.seconds_to_wait("ADMIN", "10.0.0.3"), 0)

    def test_one_key_many_doors_is_stopped_per_address(self):
        # One guess ("admin123") on many accounts: no account reaches 5, the address does at 20.
        for n in range(20):
            self.assertEqual(0, self.limiter.seconds_to_wait(f"user{n}", "10.0.0.9"))
            self.fail(f"user{n}", "10.0.0.9")
        self.assertGreater(self.limiter.seconds_to_wait("user99", "10.0.0.9"), 0)
        self.assertEqual(0, self.limiter.seconds_to_wait("user99", "10.0.0.10"))

    def test_success_clears_the_account_but_not_the_address(self):
        self.fail("alice", "10.0.0.1", 4)
        self.limiter.record_success("alice")
        self.fail("alice", "10.0.0.1", 4)
        self.assertEqual(0, self.limiter.seconds_to_wait("alice", "10.0.0.1"))
        self.fail("bob", "10.0.0.1", 12)  # 4 + 4 + 12 = 20 failures from this address
        self.assertGreater(self.limiter.seconds_to_wait("carol", "10.0.0.1"), 0)

    def test_table_stays_bounded(self):
        import login_limiter
        original = login_limiter.MAX_KEYS
        login_limiter.MAX_KEYS = 50
        try:
            for n in range(500):
                self.fail(f"random{n}", "10.0.0.1")
            self.assertLessEqual(len(self.limiter._accounts), 50)
        finally:
            login_limiter.MAX_KEYS = original


@unittest.skipUnless(os.environ.get("NOTESAPP_RUN_APP_TESTS") == "1",
                     "Set NOTESAPP_RUN_APP_TESTS=1 inside the running app container.")
class LoginRouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import app
        cls.module = app

    def setUp(self):
        self.module.LIMITER = LoginLimiter()
        self.client = self.module.app.test_client()

    def login(self, username, password, address="198.51.100.7"):
        return self.client.post("/login", data={"username": username, "password": password},
                                environ_overrides={"REMOTE_ADDR": address})

    def test_six_wrong_tries_on_one_account_end_in_429(self):
        codes = [self.login("alice", f"wrong{n}").status_code for n in range(6)]
        self.assertEqual([200] * 5 + [429], codes)

    def test_429_has_retry_after_and_a_message(self):
        for n in range(5):
            self.login("alice", f"wrong{n}")
        response = self.login("alice", "wrong")
        self.assertEqual(429, response.status_code)
        self.assertTrue(0 < int(response.headers["Retry-After"]) <= 301)
        self.assertIn(b"Too many failed attempts", response.data)

    def test_correct_password_is_refused_during_the_wait(self):
        for n in range(5):
            self.login("alice", f"wrong{n}")
        self.assertEqual(429, self.login("alice", "alicepw").status_code)

    def test_other_account_from_another_address_still_logs_in(self):
        for n in range(5):
            self.login("alice", f"wrong{n}")
        self.assertEqual(302, self.login("bob", "bobpw", address="198.51.100.8").status_code)

    def test_twenty_wrong_tries_on_many_accounts_end_in_429(self):
        names = ["admin", "alice", "bob", "carol", "dave"] * 4
        codes = [self.login(name, "not-anyones-password").status_code for name in names[:19]]
        self.assertNotIn(429, codes)
        self.login("eve", "not-anyones-password")  # 20th failure from this address
        self.assertEqual(429, self.login("frank", "frankpw").status_code)

    def test_unknown_usernames_are_counted_too(self):
        codes = [self.login("no.such.user", "x").status_code for _ in range(6)]
        self.assertEqual([200] * 5 + [429], codes)

    def test_x_real_ip_is_ignored_unless_trusted(self):
        for n in range(20):
            self.client.post("/login", data={"username": f"u{n}", "password": "x"},
                             headers={"X-Real-IP": f"203.0.113.{n}"},
                             environ_overrides={"REMOTE_ADDR": "198.51.100.7"})
        self.assertEqual(429, self.login("alice", "alicepw").status_code)


if __name__ == "__main__":
    unittest.main()
