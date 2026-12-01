"""macOS Vision OCR：处理扫描件 PDF 与图片。

实测结论（2026-12-01）：
- 本机无 tesseract / ocrmypdf
- Vision.framework 经 PyObjC 调用在无 UI 的 Python 进程中返回
  CRImageReaderError.unknownError 或 ok=False 且 results=None，
  performRequests_error_ 失败信息被吞，属系统对该运行环境的限制
- 因此在当前环境不可用，本模块保留接口，留待两种备选路径：
  1) 安装 tesseract（brew install tesseract tesseract-lang）
  2) 通过带 UI 的快捷指令 / 原生 App 调用

对台子的影响：87 个扫描件 PDF 无正文索引（约占全库 8%）。
稿件正文（docx/txt/wps/doc）不受影响，提取率 98%+。
"""
import os
import shutil
import subprocess
import tempfile


def tesseract_available():
    return shutil.which("tesseract") is not None


def vision_available():
    """Vision 是否为可用状态。

    注意：仅框架可导入不代表能跑通，实测 performRequests 会失败，
    所以默认返回 False，除非显式设置环境变量启用。
    """
    if os.environ.get("STATION_ENABLE_VISION_OCR") != "1":
        return False
    try:
        import Vision  # noqa: F401
        import Quartz  # noqa: F401
        return True
    except Exception:
        return False


def available():
    return tesseract_available() or vision_available()


def backend_name():
    if tesseract_available():
        return "tesseract"
    if vision_available():
        return "vision"
    return "none"


# ---------------- tesseract 路径（首选，若已安装） ----------------
def _ocr_tesseract(path):
    langs = "chi_sim+eng"
    code, out, err = _run(["tesseract", path, "stdout", "-l", langs])
    if code == 0:
        return out
    # 语言包不全时退回默认
    code, out, _ = _run(["tesseract", path, "stdout"])
    return out if code == 0 else ""


def _run(cmd, timeout=180):
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=timeout,
                           text=True, errors="ignore")
        return r.returncode, r.stdout, r.stderr
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError) as e:
        return 1, "", str(e)


def _pdf_to_pngs(path, max_pages=40, dpi=200):
    """用 pdftoppm 渲染 PDF 页（poppler 随 pdftotext 一起装）。"""
    if not shutil.which("pdftoppm"):
        return [], None
    tmpdir = tempfile.mkdtemp(prefix="ocr_")
    code, _, _ = _run([
        "pdftoppm", "-png", "-r", str(dpi), "-f", "1", "-l", str(max_pages),
        path, os.path.join(tmpdir, "p"),
    ], timeout=300)
    if code != 0:
        return [], tmpdir
    return sorted(
        os.path.join(tmpdir, f) for f in os.listdir(tmpdir) if f.endswith(".png")
    ), tmpdir


# ---------------- 统一入口 ----------------
def ocr_pdf(path, max_pages=40):
    """扫描件 PDF → 正文。返回 (text, method)。"""
    if tesseract_available():
        pages, tmpdir = _pdf_to_pngs(path, max_pages)
        if pages:
            try:
                texts = [t for t in (_ocr_tesseract(p) for p in pages) if t.strip()]
                return "\n".join(texts), "tesseract"
            finally:
                _cleanup(tmpdir, pages)
    if vision_available():
        return _ocr_pdf_vision(path, max_pages)
    return "", "no-ocr"


def ocr_image(path):
    if tesseract_available():
        return _ocr_tesseract(path), "tesseract"
    if vision_available():
        return _ocr_image_vision(path), "vision"
    return "", "no-ocr"


def _cleanup(tmpdir, files):
    for f in files or []:
        try:
            os.unlink(f)
        except OSError:
            pass
    if tmpdir:
        try:
            os.rmdir(tmpdir)
        except OSError:
            pass


# ---------------- Vision 路径（本机实测不可用，保留备选） ----------------
def _ocr_image_vision(path):
    try:
        import Quartz
        import Vision
        from Foundation import NSURL
    except Exception:
        return ""
    holder = {}

    def cb(req, err):
        holder["results"] = req.results() if req else None

    req = Vision.VNRecognizeTextRequest.alloc().initWithCompletionHandler_(cb)
    req.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
    req.setRecognitionLanguages_(["zh-Hans", "en-US"])
    req.setUsesLanguageCorrection_(True)
    h = Vision.VNImageRequestHandler.alloc().initWithURL_options_(
        NSURL.fileURLWithPath_(path), None)
    ok, err = h.performRequests_error_([req], None)
    if not ok:
        return ""
    out = []
    for obs in (holder.get("results") or []):
        cands = obs.topCandidates_(1)
        if cands and len(cands) > 0:
            out.append(cands[0].string())
    return "\n".join(out)


def _ocr_pdf_vision(path, max_pages):
    try:
        import Quartz
        from Foundation import NSURL
    except Exception:
        return "", "no-ocr"
    url = NSURL.fileURLWithPath_(path)
    doc = Quartz.CGPDFDocumentCreateWithURL(url)
    if doc is None:
        return "", "no-ocr"
    n = min(Quartz.CGPDFDocumentGetNumberOfPages(doc), max_pages)
    tmpdir = tempfile.mkdtemp(prefix="ocr_")
    pages = []
    texts = []
    try:
        for i in range(1, n + 1):
            page = Quartz.CGPDFDocumentGetPage(doc, i)
            if page is None:
                continue
            rect = Quartz.CGPDFPageGetBoxRect(page, Quartz.kCGPDFMediaBox)
            w = int(rect.size.width * 200 / 72)
            h = int(rect.size.height * 200 / 72)
            cs = Quartz.CGColorSpaceCreateDeviceRGB()
            ctx = Quartz.CGBitmapContextCreate(
                None, w, h, 8, 0, cs, Quartz.kCGImageAlphaNoneSkipLast)
            if ctx is None:
                continue
            Quartz.CGContextSetRGBFillColor(ctx, 1, 1, 1, 1)
            Quartz.CGContextFillRect(ctx, Quartz.CGRectMake(0, 0, w, h))
            Quartz.CGContextDrawPDFPage(ctx, page)
            img = Quartz.CGBitmapContextCreateImage(ctx)
            outp = os.path.join(tmpdir, f"p{i:03d}.png")
            u = NSURL.fileURLWithPath_(outp)
            dest = Quartz.CGImageDestinationCreateWithURL(u, "public.png", 1, None)
            if not dest:
                continue
            Quartz.CGImageDestinationAddImage(dest, img, None)
            Quartz.CGImageDestinationFinalize(dest)
            pages.append(outp)
            t = _ocr_image_vision(outp)
            if t.strip():
                texts.append(t)
        return "\n".join(texts), "vision"
    finally:
        _cleanup(tmpdir, pages)


def status():
    """自检信息，供界面展示。"""
    return {
        "backend": backend_name(),
        "tesseract": tesseract_available(),
        "vision": vision_available(),
        "pdftoppm": shutil.which("pdftoppm") is not None,
        "note": "" if available() else
                "本机 OCR 不可用，扫描件 PDF 不进正文索引；其余格式不受影响。",
    }


if __name__ == "__main__":
    import json
    print(json.dumps(status(), ensure_ascii=False, indent=2))
