import pytest
import sys

if __name__ == "__main__":
    ret = pytest.main(["tests/test_dublajtube.py", "-v"])
    sys.exit(ret)
