# Crash corpus: odd but valid files. No docstring, comments only, strange suppressions.
# purist: allow[EFF001]
# purist: allow[NOPE999] reason="unknown rule"
# purist:
x = 1  # purist: allow[MOD002] reason="   "
y = 2  # purist: allow[MOD002] reason="ok"  # purist: allow[MOD001] reason="two"
z = '''
# purist: allow[EFF001] reason="inside a string, not a comment"
'''
w: int
def f(): ...
class C: ...
lambda: 0
...
(yield_ := 1)
