import ctypes
import errno
import getpass
import os
from pathlib import Path
import runpy
import struct
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from kit.runtime import settings as kit_settings

OWNER_UID = 501
OWNER, OTHER, STRANGER = (bytes([n]) * 16 for n in (1, 2, 3))
GROUP, MEMBER = bytes([4]) * 16, bytes([5]) * 16
READ, WRITE, UNKNOWN = 1 << 1, 1 << 2, 1 << 30


class HeavyLockAclTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        scripts = Path(kit_settings.__file__).resolve().parents[1] / "scripts"
        cls.api = runpy.run_path(str(scripts / "heavy-lock.py"))
        cls.g = cls.api["acl_grant"].__globals__
        cls.GRANTS, cls.UNDETERMINED = cls.api["ACL_GRANTS"], cls.api["ACL_UNDETERMINED"]

    def grant(self, entries, kinds=None, members=((), False), accounts=None, descriptor=-1):
        """acl_grant for `entries` with every lookup answered by tables."""
        kinds = kinds if kinds is not None else {OTHER: "user", STRANGER: "user", GROUP: "group", OWNER: "user"}
        accounts = accounts if accounts is not None else [SimpleNamespace(pw_uid=OWNER_UID),
                                                          SimpleNamespace(pw_uid=OWNER_UID + 1)]

        def uid_guid(uid):
            return OWNER if uid == OWNER_UID else OTHER

        fakes = dict(read_acl=lambda _: entries, uid_guid=uid_guid, identity=lambda guid: kinds.get(guid),
                     gid_guid=lambda gid: GROUP, group_members=lambda guid: members)
        with patch.dict(self.g, fakes), patch("pwd.getpwall", return_value=accounts):
            return self.api["acl_grant"](descriptor, OWNER_UID)

    def test_acl_grant_reports_only_proven_or_undetermined_access_for_other_identities(self):
        owner_p, nobody, everyone = (self.api[n] for n in ("OWNER_PRINCIPAL", "NOBODY_PRINCIPAL", "EVERYONE_PRINCIPAL"))
        group_p = self.api["GROUP_PRINCIPAL"]
        fd = os.open("/", os.O_RDONLY)
        self.addCleanup(os.close, fd)
        table = [
            ("no ACL", None, None),
            ("only a deny", [(False, False, OTHER, READ)], None),
            ("inherit-only allow", [(True, True, OTHER, READ)], None),
            ("zero rights", [(True, False, OTHER, 0)], None),
            ("owner principal", [(True, False, owner_p, READ)], None),
            ("nobody principal", [(True, False, nobody, READ)], None),
            ("the owner's own GUID", [(True, False, OWNER, READ)], None),
            ("another user", [(True, False, OTHER, READ)], self.GRANTS),
            ("generic read expands", [(True, False, OTHER, 1 << 24)], self.GRANTS),
            ("unknown identity", [(True, False, bytes([9]) * 16, READ)], self.UNDETERMINED),
            ("unrecognized right", [(True, False, OTHER, UNKNOWN)], self.UNDETERMINED),
            ("denied for that user first", [(False, False, OTHER, READ), (True, False, OTHER, READ)], None),
            ("denied for everyone first", [(False, False, everyone, READ), (True, False, OTHER, READ)], None),
            ("denied only for a stranger", [(False, False, STRANGER, READ), (True, False, OTHER, READ)], self.GRANTS),
            ("everyone allow reaches an account", [(True, False, everyone, READ)], self.GRANTS),
            ("group allow without a complete membership", [(True, False, GROUP, READ)], self.UNDETERMINED),
            ("owning group without a complete membership", [(True, False, group_p, READ)], self.UNDETERMINED),
        ]
        for label, entries, expected in table:
            with self.subTest(label):
                self.assertEqual(self.grant(entries, descriptor=fd), expected)
        with self.subTest("everyone with no other account"):
            self.assertEqual(self.grant([(True, False, everyone, READ)],
                                        accounts=[SimpleNamespace(pw_uid=OWNER_UID)]), self.UNDETERMINED)
        with self.subTest("account list unreadable"):
            with patch.dict(self.g, dict(read_acl=lambda _: [(True, False, everyone, READ)],
                                         uid_guid=lambda uid: OWNER)), patch("pwd.getpwall", side_effect=OSError):
                self.assertEqual(self.api["acl_grant"](-1, OWNER_UID), self.UNDETERMINED)
        with self.subTest("owning group unreadable"):
            self.assertEqual(self.grant([(True, False, group_p, READ)], descriptor=-1), self.UNDETERMINED)
        with self.subTest("ACL unreadable"):
            def broken(_):
                raise OSError(errno.EIO, "Input/output error")
            with patch.dict(self.g, read_acl=broken):
                self.assertEqual(self.api["acl_grant"](-1, OWNER_UID),
                                 "can't have its ACL read: Input/output error")

    def test_group_allows_reach_only_members_a_complete_membership_names(self):
        group_p = self.api["GROUP_PRINCIPAL"]
        allow = [(True, False, GROUP, READ)]
        members = lambda *guids: (tuple(guids), True)
        self.assertIsNone(self.grant(allow, members=members()))
        self.assertIsNone(self.grant(allow, members=members(OWNER)))
        self.assertEqual(self.grant(allow, members=members(OWNER, OTHER)), self.GRANTS)
        self.assertEqual(self.grant(allow, members=members(OTHER)), self.GRANTS)
        self.assertEqual(self.grant(allow, members=members(OTHER), kinds={}), self.UNDETERMINED)
        self.assertEqual(self.grant([(True, False, GROUP, UNKNOWN)], members=members(OTHER)), self.UNDETERMINED)
        covered = [(False, False, OTHER, READ), (True, False, GROUP, READ)]
        self.assertIsNone(self.grant(covered, members=members(OTHER)))
        fd = os.open("/", os.O_RDONLY)
        self.addCleanup(os.close, fd)
        self.assertEqual(self.grant([(True, False, group_p, READ)], members=members(OTHER), descriptor=fd), self.GRANTS)

    def test_requester_and_deny_matching_follow_the_ordered_acl_rules(self):
        requester, might_match, expanded = (self.api[n] for n in ("requester", "might_match", "expanded"))
        group_p = self.api["GROUP_PRINCIPAL"]
        with patch.dict(self.g, identity=lambda guid: {OTHER: "user", STRANGER: "user", GROUP: "group"}.get(guid)):
            self.assertIsNone(requester(OTHER, READ, [(OTHER, READ)]))
            self.assertTrue(requester(OTHER, READ | WRITE, [(OTHER, READ)]))
            self.assertFalse(requester(OTHER, UNKNOWN, []))
            self.assertFalse(requester(OTHER, READ, [(GROUP, READ)]))  # a group deny might match the user
            self.assertFalse(requester(OTHER, READ, [(group_p, READ)]))
            self.assertTrue(requester(OTHER, READ, [(STRANGER, READ)]))  # another user's deny never matches
            self.assertTrue(requester(OTHER, READ, [(GROUP, WRITE)]))  # a deny of other rights
            self.assertTrue(requester(OTHER, READ | WRITE, [(GROUP, READ)]))
            self.assertFalse(might_match(self.api["NOBODY_PRINCIPAL"], OTHER))
            self.assertFalse(might_match(self.api["OWNER_PRINCIPAL"], OTHER))
            self.assertTrue(might_match(OTHER, OTHER))
            self.assertFalse(might_match(STRANGER, OTHER))
            self.assertTrue(might_match(group_p, OTHER))
            self.assertTrue(might_match(bytes([9]) * 16, OTHER))
        self.assertEqual(expanded(1 << 21), expanded(1 << 24) | expanded(1 << 23) | expanded(1 << 22))
        self.assertEqual(expanded((1 << 22) | UNKNOWN), (1 << 3) | UNKNOWN)
        self.assertEqual(expanded(READ), READ)

    def test_lookups_answer_undetermined_unless_the_system_names_the_identity(self):
        uid_guid, gid_guid, identity = (self.api[n] for n in ("uid_guid", "gid_guid", "identity"))
        Undetermined = self.api["Undetermined"]

        def lib(uid_result=0, gid_result=0, to_id=(0, 0, 0)):
            def fill(number, found):
                found[0:16] = bytes([7]) * 16
                return uid_result if found is not None else 0

            def to_id_call(guid, ident, kind):
                result, value, which = to_id
                ident._obj.value, kind._obj.value = value, which
                return result
            return SimpleNamespace(mbr_uid_to_uuid=fill, mbr_gid_to_uuid=lambda n, f: gid_result,
                                   mbr_uuid_to_id=to_id_call)
        with patch.dict(self.g, libsystem=lambda: lib()):
            self.assertEqual(uid_guid(0), bytes([7]) * 16)
            self.assertEqual(gid_guid(0), bytes(16))
        with patch.dict(self.g, libsystem=lambda: lib(uid_result=1, gid_result=1)):
            with self.assertRaises(Undetermined):
                uid_guid(0)
            with self.assertRaises(Undetermined):
                gid_guid(0)
        with patch.dict(self.g, libsystem=lambda: lib()), patch("grp.getgrgid", side_effect=KeyError):
            with self.assertRaises(Undetermined):
                gid_guid(12345)
        root = os.getuid()
        for to_id, expected in (((0, root, 0), "user"), ((0, os.getgid(), 1), "group"), ((1, 0, 0), None),
                                ((0, 4000000, 0), None), ((0, 4000000, 1), None), ((0, 0, 7), None)):
            with self.subTest(to_id=to_id), patch.dict(self.g, libsystem=lambda to_id=to_id: lib(to_id=to_id)):
                self.assertEqual(identity(bytes(16)), expected)
        self.assertEqual(self.api["group_members"](GROUP), ((), False))


def fake_lib(**overrides):
    base = dict(acl_get_fd_np=lambda fd, kind: 1, acl_dup=lambda acl: 2, acl_valid=lambda copy: 0,
                acl_free=lambda pointer: 0, acl_size=lambda acl: 44,
                acl_copy_ext_native=lambda native, acl, size: _native(native, size),
                acl_get_entry=lambda acl, which, entry: _end())
    base.update(overrides)
    return SimpleNamespace(**base)


def _native(native, size, magic=0x012cc16d, count=0):
    data = struct.pack("=I", magic).ljust(36, b"\0") + struct.pack("=I", count) + bytes(max(0, size - 40))
    ctypes.memmove(native, data[:size], min(size, len(data)))
    return size


def _end():
    ctypes.set_errno(errno.EINVAL)
    return -1


class HeavyLockAclReadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        scripts = Path(kit_settings.__file__).resolve().parents[1] / "scripts"
        cls.api = runpy.run_path(str(scripts / "heavy-lock.py"))
        cls.g = cls.api["read_acl"].__globals__

    def read(self, **overrides):
        with patch.dict(self.g, libsystem=lambda: fake_lib(**overrides)):
            return self.api["read_acl"](3)

    def test_read_acl_refuses_every_inconsistent_answer_of_the_system(self):
        def no_acl(errno_value):
            def call(fd, kind):
                ctypes.set_errno(errno_value)
                return 0
            return call

        def failing(value, number=errno.EIO):
            def call(*_):
                ctypes.set_errno(number)
                return value
            return call
        self.assertEqual(self.read(), [])
        self.assertIsNone(self.read(acl_get_fd_np=no_acl(errno.ENOENT)))
        cases = {
            "unreadable": dict(acl_get_fd_np=no_acl(errno.EACCES)),
            "no copy": dict(acl_dup=failing(0)),
            "invalid copy": dict(acl_valid=failing(-1)),
            "size failure": dict(acl_size=failing(-1)),
            "short size": dict(acl_size=lambda acl: 10),
            "partial entry": dict(acl_size=lambda acl: 50),
            "too many": dict(acl_size=lambda acl: 44 + 24 * 129),
            "copy failure": dict(acl_copy_ext_native=failing(-1)),
            "copy size differs": dict(acl_copy_ext_native=lambda n, a, s: s - 1),
            "wrong magic": dict(acl_copy_ext_native=lambda n, a, s: _native(n, s, magic=1)),
            "wrong count": dict(acl_copy_ext_native=lambda n, a, s: _native(n, s, count=1)),
            "walk finds more": dict(acl_get_entry=lambda acl, which, entry: 0),
            "walk ends wrongly": dict(acl_get_entry=failing(-1, errno.EIO)),
        }
        for label, overrides in cases.items():
            with self.subTest(label), self.assertRaises(OSError):
                self.read(**overrides)
        freed = []
        with self.assertRaises(OSError):
            self.read(acl_valid=failing(-1), acl_free=lambda pointer: freed.append(pointer) or 0)
        self.assertEqual(freed, [2, 1])

    def test_a_real_extended_acl_on_a_private_folder_is_read_and_judged(self):
        if sys.platform != "darwin":
            self.skipTest("extended ACLs are a macOS facility")
        user = getpass.getuser()
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory) / "locks"
            folder.mkdir(mode=0o700)
            descriptor = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
            self.addCleanup(os.close, descriptor)
            self.assertIsNone(self.api["read_acl"](descriptor))
            self.assertIsNone(self.api["acl_grant"](descriptor, os.getuid()))
            for rule in ("%s deny write" % user, "%s allow list,search" % user, "%s allow read,only_inherit" % user):
                subprocess.run(["chmod", "+a", "user:" + rule, str(folder)], check=True)
            entries = self.api["read_acl"](descriptor)
            self.assertEqual(sorted((allow, only) for allow, only, _, _ in entries), [(False, False), (True, False), (True, True)])
            self.assertEqual(len({guid for _, _, guid, _ in entries}), 1)
            self.assertIsNone(self.api["acl_grant"](descriptor, os.getuid()))  # every entry names the owner
            self.assertEqual(self.api["acl_grant"](descriptor, os.getuid() + 12345), self.api["ACL_GRANTS"])  # the user is then another identity
            folder.chmod(0o700)
            opened = self.api["open_folder"](str(folder))
            os.close(opened)


if __name__ == "__main__":
    unittest.main()
