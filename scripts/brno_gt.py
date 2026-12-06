"""Safe loader for BrnoCompSpeed gt_data.pkl (Python 2 pickles from an external archive).

Only numpy array/scalar reconstruction, dtype and set are allowed; anything else raises.
"""
import pickle
import sys

import numpy as np

_ALLOWED = {
    ("numpy.core.multiarray", "_reconstruct"): np.core.multiarray._reconstruct,
    ("numpy", "ndarray"): np.ndarray,
    ("numpy", "dtype"): np.dtype,
    ("numpy.core.multiarray", "scalar"): np.core.multiarray.scalar,  # numpy scalar from dtype + raw bytes; runs no code
    ("__builtin__", "set"): set,
    ("builtins", "set"): set,
}


class _SafeUnpickler(pickle.Unpickler):
    def find_class(self, module, name):
        try:
            return _ALLOWED[(module, name)]
        except KeyError:
            raise pickle.UnpicklingError(f"blocked global {module}.{name}")


def load_gt(path):
    with open(path, "rb") as f:
        return _SafeUnpickler(f, encoding="latin1").load()


if __name__ == "__main__":
    gt = load_gt(sys.argv[1])
    for k, v in gt.items():
        s = repr(v)
        print(k, type(v).__name__, (len(v) if hasattr(v, "__len__") else ""), s[:300])
