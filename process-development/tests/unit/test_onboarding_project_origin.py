import unittest
from unittest.mock import patch

from kit.runtime.dispatch import Refused
from kit.runtime.registration import registered_remote


class OnboardingProjectOriginTests(unittest.TestCase):
    binding = dict(root="/checkout", slug="org/glory")

    def test_github_https_and_ssh_clones_bind_the_same_project(self):
        for remote in ("https://github.com/Org/Glory.git", "git@github.com:org/glory.git", "ssh://git@github.com/org/glory"):
            with self.subTest(remote=remote), patch("kit.runtime.registration.git", return_value=remote):
                self.assertEqual(registered_remote(self.binding, {}), remote)

    def test_private_git_transport_uses_the_registered_projects_admin_configuration(self):
        remote = "ssh://git.internal/team/glory"
        with patch("kit.runtime.registration.git", return_value=remote):
            self.assertEqual(registered_remote(self.binding, {"projectRemotes":{"org/glory":remote}}), remote)

    def test_another_projects_registered_transport_cannot_onboard_this_checkout(self):
        remote = "ssh://git.internal/team/multipli"
        with patch("kit.runtime.registration.git", return_value=remote), self.assertRaises(Refused):
            registered_remote(self.binding, {"projectRemotes":{"org/multipli":remote}})
