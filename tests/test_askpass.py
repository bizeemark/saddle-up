"""The app's own SSH askpass: how it asks, and that the backend finds it."""

import os
import sys
import unittest
from unittest import mock

PROJECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT)

from saddleup.gui import askpass, backend  # noqa: E402


class KindTest(unittest.TestCase):
    def test_password_is_secret(self):
        self.assertEqual(askpass.kind_of("alex@devbox's password: ", None), askpass.SECRET)
        self.assertEqual(askpass.kind_of("Enter passphrase for key '/x': ", ""),
                         askpass.SECRET)

    def test_yes_no_question_is_plain_text(self):
        prompt = ("Are you sure you want to continue connecting "
                  "(yes/no/[fingerprint])? ")
        self.assertEqual(askpass.kind_of(prompt, None), askpass.TEXT)

    def test_ssh_hints(self):
        self.assertEqual(askpass.kind_of("Allow use of key?", "confirm"), askpass.CONFIRM)
        self.assertEqual(askpass.kind_of("Confirm user presence", "none"), askpass.NOTICE)


class LookupTest(unittest.TestCase):
    def test_finds_the_source_tree_copy(self):
        self.assertEqual(backend.builtin_askpass(),
                         os.path.join(PROJECT, "bin", "saddle-up-askpass"))

    def test_ksshaskpass_first_then_builtin(self):
        with mock.patch("shutil.which", lambda p: "/usr/bin/ksshaskpass"
                        if p == "ksshaskpass" else "/usr/bin/" + p):
            self.assertEqual(backend._askpass(), "/usr/bin/ksshaskpass")
        with mock.patch("shutil.which", lambda p: "/usr/bin/" + p
                        if p != "ksshaskpass" else None):
            self.assertEqual(backend._askpass(), backend.builtin_askpass())


if __name__ == "__main__":
    unittest.main()
