"""The wire format for rendering one moment on another machine (app.clipper.remote, render/gha/run_job.py).

``render.render_moment`` is the expensive part of a clip, and its inputs are plain dataclasses (the moment, the
words, the edit plan with its stock clips and memes, the per-second signals, the source's media info) plus a few
files. :func:`encode` turns them into JSON, replacing each absolute path to an existing file by an asset id (the
caller decides which files may leave the machine); :func:`decode` rebuilds them on the other side with the files
it downloaded. Only the dataclasses listed in ``_TYPES`` can be built, so a request can never make the decoder
construct anything else.

Pure Python plus numpy, so the runner and the owner's machine share it, and a format change ships in one commit.
"""
from __future__ import annotations

import dataclasses
import math
import os
from pathlib import Path, PurePath
from typing import Callable, Optional

import numpy as np

FORMAT = 1


def _types() -> dict:
    from .broll import StockClip
    from .edit import Beat, Cutaway, EditPlan, MemeOverlay, Reaction
    from .media import MediaInfo
    from .memes import MemeClip
    from .moments import Moment
    from .render import ClipPlan
    from .signals import Signals
    from .transcribe import Word

    return {cls.__name__: cls for cls in (StockClip, Beat, Cutaway, EditPlan, MemeOverlay, Reaction, MediaInfo,
                                          MemeClip, Moment, ClipPlan, Signals, Word)}


class CodecError(ValueError):
    pass


def encode(value: object, file_ref: Optional[Callable[[str], Optional[str]]] = None) -> object:
    """JSON-able form of ``value``. ``file_ref(path)`` is asked about every absolute path to an existing file and
    returns its asset id, or None to leave the string as text; it raises to refuse a file."""
    types = _types()

    def enc(v):
        if v is None or isinstance(v, (bool, int)):
            return v
        if isinstance(v, float):
            return v if math.isfinite(v) else {"__f__": repr(v)}
        if isinstance(v, (np.floating, np.integer)):
            return enc(v.item())
        if isinstance(v, np.ndarray):
            return {"__nd__": [enc(float(x)) for x in v.ravel().tolist()], "shape": list(v.shape), "dtype": str(v.dtype)}
        if isinstance(v, PurePath):
            v = str(v)
            if file_ref and os.path.isabs(v) and os.path.isfile(v):
                ref = file_ref(v)
                if ref is not None:
                    return {"__a__": ref, "path": True}
            return {"__p__": v}
        if isinstance(v, str):
            if file_ref and len(v) < 1024 and os.path.isabs(v) and os.path.isfile(v):
                ref = file_ref(v)
                if ref is not None:
                    return {"__a__": ref}
            return v
        if isinstance(v, tuple):
            return {"__t__": [enc(x) for x in v]}
        if isinstance(v, list):
            return [enc(x) for x in v]
        if isinstance(v, dict):
            if not all(isinstance(k, str) for k in v):
                raise CodecError("dict keys must be strings")
            return {"__m__": {k: enc(x) for k, x in v.items()}}
        if dataclasses.is_dataclass(v) and not isinstance(v, type):
            name = type(v).__name__
            if types.get(name) is not type(v):
                raise CodecError(f"cannot send a {name}")
            return {"__dc__": name, "f": {f.name: enc(getattr(v, f.name)) for f in dataclasses.fields(v)}}
        raise CodecError(f"cannot send a {type(v).__name__}")

    return enc(value)


def decode(value: object, assets: Optional[dict] = None) -> object:
    """Rebuild what :func:`encode` sent; asset ids become the local paths in ``assets``."""
    types = _types()
    assets = assets or {}

    def dec(v):
        if v is None or isinstance(v, (bool, int, float, str)):
            return v
        if isinstance(v, list):
            return [dec(x) for x in v]
        if not isinstance(v, dict):
            raise CodecError("unexpected value")
        if "__f__" in v:
            text = str(v["__f__"])
            if text not in ("inf", "-inf", "nan"):
                raise CodecError("bad float")
            return float(text)
        if "__nd__" in v:
            return np.asarray([dec(x) for x in v["__nd__"]], dtype=np.dtype(str(v.get("dtype") or "float64"))
                              ).reshape([int(n) for n in v.get("shape") or [-1]])
        if "__p__" in v:
            return Path(str(v["__p__"]))
        if "__a__" in v:
            ref = str(v["__a__"])
            if ref not in assets:
                raise CodecError(f"asset {ref[:40]} was not delivered")
            return Path(assets[ref]) if v.get("path") else str(assets[ref])
        if "__t__" in v:
            return tuple(dec(x) for x in v["__t__"])
        if "__m__" in v:
            return {str(k): dec(x) for k, x in dict(v["__m__"]).items()}
        if "__dc__" in v:
            cls = types.get(str(v["__dc__"]))
            if cls is None:
                raise CodecError(f"cannot build a {str(v['__dc__'])[:40]}")
            known = {f.name for f in dataclasses.fields(cls)}
            fields = {k: dec(x) for k, x in dict(v.get("f") or {}).items() if k in known}
            return cls(**fields)
        raise CodecError("unexpected object")

    return dec(value)
