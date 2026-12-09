import os
import tempfile

# isolate tests from the real data folder (must run before kiloframe.config is imported)
os.environ["KILOFRAME_DATA"] = tempfile.mkdtemp(prefix="kiloframe-test-")
