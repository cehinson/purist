import unittest

from strictpy.io.allowlist_file import load_allowlist
from strictpy.semantic.allowlist import build_allowlist


class AllowlistTest(unittest.TestCase):
    def test_allows_exact_names_and_prefixes(self) -> None:
        allowlist = build_allowlist(("json.dumps", "math.*"))
        self.assertTrue(allowlist.allows("json.dumps"))
        self.assertTrue(allowlist.allows("math.sqrt"))
        self.assertFalse(allowlist.allows("json.dump"))
        self.assertFalse(allowlist.allows("mathx.sqrt"))
        self.assertFalse(allowlist.allows("math"))

    def test_allows_never_streams_under_a_pure_pattern(self) -> None:
        allowlist = load_allowlist(())
        self.assertTrue(allowlist.allows("typing.cast"))
        for name in ("typing.IO.write", "typing.TextIO.read", "typing.BinaryIO.flush"):
            self.assertFalse(allowlist.allows(name), name)

    def test_load_allowlist_shipped_file_covers_common_stdlib(self) -> None:
        allowlist = load_allowlist(("vendor.money.*",))
        for name in (
            "builtins.len",
            "builtins.str.join",
            "builtins.locals",
            "dataclasses.replace",
            "ast.walk",
            "_io.BytesIO.__init__",
            "io.StringIO.getvalue",
            "posixpath.join",
            "ntpath.splitext",
            "_pickle.dumps",
            "sys.intern",
            "sys.getfilesystemencoding",
            "builtins.ExceptionGroup.__new__",
            "builtins.BaseExceptionGroup.derive",
            "urllib.request.Request.get_full_url",
        ):
            self.assertTrue(allowlist.allows(name), name)
        for name in (
            "builtins.print",
            "builtins.open",
            "random.random",
            "pathlib.Path.read_text",
            "posixpath.abspath",
            "posixpath.realpath",
            "posixpath.exists",
            "pickle.loads",
            "urllib.request.urlopen",
            "sys.exit",
            "sys.setrecursionlimit",
        ):
            self.assertFalse(allowlist.allows(name), name)
        self.assertTrue(allowlist.allows("vendor.money.Money.add"))


if __name__ == "__main__":
    unittest.main()
