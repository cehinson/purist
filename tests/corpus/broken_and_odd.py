# Crash corpus: odd but valid files. No docstring, comments only, strange suppressions.
# strictpy: allow[EFF001]
# strictpy: allow[NOPE999] reason="unknown rule"
# strictpy:
x = 1  # strictpy: allow[MOD002] reason="   "
y = 2  # strictpy: allow[MOD002] reason="ok"  # strictpy: allow[MOD001] reason="two"
z = '''
# strictpy: allow[EFF001] reason="inside a string, not a comment"
'''
w: int
def f(): ...
class C: ...
lambda: 0
...
(yield_ := 1)
