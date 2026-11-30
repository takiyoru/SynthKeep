import os
import sys

out = os.path.join(os.environ.get("TEMP", "."), "probe_msvc.txt")
with open(out, "w", encoding="utf-8") as f:
    f.write("executable=%r\nargv=%r\n" % (sys.executable, sys.argv))
