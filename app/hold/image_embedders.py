"""THE IMAGE EMBEDDERS THE PLATFORM KNOWS, and the input each one wants
(operator, 2026-12-15, verbatim: "Match the model: bicubic at 1120, tell
Architecture and make is permanent: an image embedder must carry these
information so that a collection using it adopts the optimal setting
automatically. If the original image is smaller it shall not be upscaled since
no new details can be generated, only embedding time will increase").

An image embedder is named by its PROJECTOR (09 §9.3 `space.figures.projector`,
the file loaded beside the text weights as `${WEIGHTS:MMProj}`). Its entry is
what its own preprocessing does — the projector's GGUF keys, read the way the
engine reads them — so a collection whose `[space.figures]` names that
projector takes its `input` from here, with nothing to type (RULE 2):
`template.figure_input` fills what the recipe does not state. The figure is
then resampled ONCE, by Pillow with the engine's own filter, straight to the
size the engine would make of it (`describer.fitted`), and the engine copies
it as it is: the pixels the model sees are the ones `input_sha256` covers.

Measured, not assumed (docs/notes/figure-embeddings.md D10): Pillow 12.3.0's
BICUBIC and llama.cpp 7c02357's `resize_pillow` gave the same bytes on 88
resizes (the 32 plates of the figure set and 12 noise images from 5×300 to
8192×5461, both filters), and `fitted` is the engine's
`mtmd_image_preprocessor_longest_edge::get_target_size` line for line.

STANDARD, WRITTEN DOWN (CLAUDE.md, "do not reinvent the wheel"): the GGUF
metadata (`clip.vision.preproc_image_size`, `clip.vision.patch_size`,
`clip.vision.spatial_merge_size`, `clip.projector_type`) is where llama.cpp
reads the same facts. Reading them from the file at `hold collection new`
would make a new projector need no entry here; it pays once a second image
embedder is served, and needs the projector file reachable where `new` runs.
Until then the entry is a literal, held to the keys it was read from."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ImageEmbedder:
    """What one projector's preprocessing is, and where that was read."""
    projector: str          # sha256 of the projector file
    label: str
    max_side: int           # the longest edge it is fed (`clip.vision.preproc_image_size`)
    filter: str             # the engine's resampling filter for it (describer.FILTERS)
    grid: int               # patch × spatial merge: every side is a multiple of it
    read_from: str          # the GGUF keys and the engine's code the entry states

    def input(self) -> dict[str, Any]:
        """Its `space.figures.input` (09 §9.3) under this platform's Pillow."""
        from .describer import resizer_name
        return {"max_side": self.max_side, "format": "png", "resizer": resizer_name(self.filter),
                "grid": self.grid}


#: Nemotron 3.5.1 Embed's projector (default_space.FIGURES, D8): Pixtral's
#: vision tower, patch 14 merged 2×2, fed 1,120 px on the longer side
NEMOTRON_351 = ImageEmbedder(
    projector="sha256:4f0eace17a7ad68f10dfd65970ded4980a02a3f8f3ef715186e374ba049a34bf",
    label="Nemotron 3.5.1 Embed 1B projector (nemotron-3.5.1-embed-1b-mmproj-f16.gguf)",
    max_side=1120, filter="bicubic", grid=28,
    read_from=("clip.projector_type pixtral, clip.vision.preproc_image_size 1120, "
               "clip.vision.patch_size 14, clip.vision.spatial_merge_size 2; llama.cpp 7c02357 "
               "tools/mtmd: PROJECTOR_TYPE_PIXTRAL sets RESIZE_ALGO_BICUBIC, PAD_NONE, "
               "image_floor_before_align, at most 40 × 40 merged tokens"),
)

KNOWN: dict[str, ImageEmbedder] = {e.projector: e for e in (NEMOTRON_351,)}


def of(projector: Any) -> ImageEmbedder | None:
    """The entry for `projector`, or None for one the platform does not know."""
    return KNOWN.get(projector) if isinstance(projector, str) else None
