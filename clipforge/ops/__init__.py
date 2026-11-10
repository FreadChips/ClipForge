"""导入即注册。新增算子：写一个 Op 子类并加 @register，再在这里导入。"""

from clipforge.ops import embed, ocr, overlay, phash, quality, slowmo  # noqa: F401
from clipforge.ops.shots import ShotDetector  # noqa: F401
