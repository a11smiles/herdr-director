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

    def test_private_git_transport_is_this_projects_own_admin_configuration_never_another_projects(self):
        cases = [("org/glory", "ssh://git.internal/team/glory", None), ("org/multipli", "ssh://git.internal/team/multipli", Refused)]
        for registered, remote, refusal in cases:
            with self.subTest(registered=registered), patch("kit.runtime.registration.git", return_value=remote):
                config = {"projectRemotes": {registered: remote}}
                if refusal:
                    with self.assertRaises(refusal):
                        registered_remote(self.binding, config)
                else:
                    self.assertEqual(registered_remote(self.binding, config), remote)
