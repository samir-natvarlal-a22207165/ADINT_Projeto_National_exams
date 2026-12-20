"""PDF helpers for the Correction Service (no Flask / database dependency).

split_pdf_into_pages and cover_qr_codes_with_gray_squares are used as they
are in process_student_answers.py. The latter is the main cover of the QR
codes; a check of the page corners and, only where a QR code is still
visible, grey boxes plus fixed grey corner squares are the fallback (it
happens on printed, not scanned, pdfs and on shifted or scaled scans).
"""
import cv2
import numpy as np
import pymupdf

from process_student_answers import cover_qr_codes_with_gray_squares, split_pdf_into_pages

QUESTIONS = 4
SHEET_PAGES = QUESTIONS + 1
CORNER_FRACTION = 0.16  # of the page width: the QR codes take 90 of 612 points, the title starts after 100
GRAY = (0.5, 0.5, 0.5)
RENDER_SCALES = (2, 3, 4, 5, 6)  # the QR codes are small, a retry at a higher scale reads most of the missed ones
COVER_MARGIN = 1.1  # the grey square over a QR code left uncovered is this much larger than the code


class ScanError(ValueError):
    """The uploaded file cannot be used as a scan of resolution sheets."""


class InvalidPdfError(ScanError):
    """not a readable, unencrypted, nonempty pdf."""


def corner_clips(rect):
    """Areas of a page where the QR code is searched, clockwise from the top left."""
    width, height = rect.width * 0.25, rect.height * 0.18
    return [
        pymupdf.Rect(rect.x0, rect.y0, rect.x0 + width, rect.y0 + height),
        pymupdf.Rect(rect.x1 - width, rect.y0, rect.x1, rect.y0 + height),
        pymupdf.Rect(rect.x1 - width, rect.y1 - height, rect.x1, rect.y1),
        pymupdf.Rect(rect.x0, rect.y1 - height, rect.x0 + width, rect.y1),
    ]


def render_gray(page, scale, clip=None):
    pixmap = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), clip=clip, colorspace=pymupdf.csRGB, alpha=False)
    image = np.frombuffer(pixmap.samples, dtype=np.uint8).reshape(pixmap.height, pixmap.width, 3)
    return cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)


def read_qr_value(page):
    """Value of the QR code of a page, or None.

    The corners are tried clockwise (top left, top right, bottom right,
    bottom left) and the first QR code that can be decoded wins. The ArUco
    detector reads the small printed QR codes more reliably than the classic
    one, so it goes first; the classic detector is only used when it finds
    nothing, at increasing resolutions.
    """
    aruco, classic = cv2.QRCodeDetectorAruco(), cv2.QRCodeDetector()
    for detector, scales in ((aruco, RENDER_SCALES[:1]), (classic, RENDER_SCALES)):
        for scale in scales:
            for clip in corner_clips(page.rect):
                value, _, _ = detector.detectAndDecode(render_gray(page, scale, clip))
                if value:
                    return value
    return None


def parse_qr_value(value):
    """(sheet value, page number) of a page QR code "<sheet>:<n>"; a bare sheet value has no page number."""
    sheet, _, number = value.rpartition(":")
    if sheet and number.isascii() and number.isdigit():
        return sheet, int(number)
    return value, None


def page_png(page_document):
    return page_document[0].get_pixmap(
        matrix=pymupdf.Matrix(2, 2),
        colorspace=pymupdf.csRGB,
        alpha=False,
    ).tobytes("png")


def group_pages(labels):
    """Group the pages of a scan by sheet, in order of first appearance.

    labels has the (sheet value, page number) of every page, None when the QR
    code cannot be read. A group is {"value", "pages": {page number: [pdf pages]},
    "run": [pdf pages] (printed without page numbers), "bad": [pdf pages whose
    page number is out of range]}; pdf pages are counted from 1.
    """
    groups, numbered, problems = [], {}, []
    for index, label in enumerate(labels, start=1):
        if label is None:
            problems.append("page %d of the PDF has no readable QR code" % index)
            continue
        value, number = label
        if number is None:
            # old sheets: only a run of consecutive pages with the same value is one sheet
            last = groups[-1] if groups else None
            if last and last["run"] and last["value"] == value and last["run"][-1] == index - 1:
                last["run"].append(index)
            else:
                groups.append({"value": value, "pages": {}, "run": [index], "bad": []})
            continue
        group = numbered.get(value)
        if group is None:
            group = numbered[value] = {"value": value, "pages": {}, "run": [], "bad": []}
            groups.append(group)
        if 1 <= number <= SHEET_PAGES:
            group["pages"].setdefault(number, []).append(index)
        else:
            group["bad"].append(index)
    return groups, problems


def sheet_problems(group):
    """Problems that keep a group of pages from being a usable sheet (empty if usable)."""
    value, pages = group["value"][:40], group["pages"]  # a QR code can hold anything
    if group["run"]:
        run = group["run"]
        if len(run) != SHEET_PAGES:
            return ["sheet %s (pages %d-%d of the PDF) has %d page(s), expected %d"
                    % (value, run[0], run[-1], len(run), SHEET_PAGES)]
        group["pages"] = {number: [page] for number, page in enumerate(run, start=1)}
        return []
    problems = ["page %d of the PDF: sheet %s has a page number outside 1-%d" % (page, value, SHEET_PAGES)
                for page in group["bad"]]
    missing = [number - 1 for number in range(2, SHEET_PAGES + 1) if number not in pages]
    if missing:
        problems.append("sheet %s: question%s %s missing"
                        % (value, "s" if len(missing) > 1 else "", ", ".join(str(n) for n in missing)))
    for number in range(2, SHEET_PAGES + 1):
        if len(pages.get(number, ())) > 1:
            problems.append("sheet %s: question %d appears on pages %s of the PDF"
                            % (value, number - 1, ", ".join(str(p) for p in pages[number])))
    return problems


def black_out_corners(page_document):
    """Cover the four corners where Printing puts the QR codes with grey squares.

    The squares are a bit larger than the QR codes (90 of 612 points) so that a
    shifted or scaled scan is still covered, and stay clear of the page title.
    """
    page = page_document[0]
    side = page.rect.width * CORNER_FRACTION
    for x in (page.rect.x0, page.rect.x1 - side):
        for y in (page.rect.y0, page.rect.y1 - side):
            page.draw_rect(pymupdf.Rect(x, y, x + side, y + side), color=None, fill=GRAY, overlay=True)


def find_qr_codes(page):
    """Boxes (in page coordinates) of the QR codes that can be detected in the corners of a page.

    Detection only, nothing is decoded. Both detectors are used, as read_qr_value does.
    """
    boxes = []
    for detector in (cv2.QRCodeDetectorAruco(), cv2.QRCodeDetector()):
        for clip in corner_clips(page.rect):
            found, quadrilaterals = detector.detectMulti(render_gray(page, 2, clip))
            for points in (quadrilaterals if found else ()):
                xs, ys = points[:, 0] / 2 + clip.x0, points[:, 1] / 2 + clip.y0  # pixels at scale 2 -> page points
                boxes.append(pymupdf.Rect(float(xs.min()), float(ys.min()), float(xs.max()), float(ys.max())))
    return boxes


def cover_boxes(page_document, boxes):
    """Grey squares over the detected QR codes, a little larger than the codes."""
    page = page_document[0]
    grow = (COVER_MARGIN - 1) / 2
    for box in boxes:
        box = pymupdf.Rect(box.x0 - box.width * grow, box.y0 - box.height * grow,
                           box.x1 + box.width * grow, box.y1 + box.height * grow)
        page.draw_rect(box, color=None, fill=GRAY, overlay=True)


def cover_qr_codes(question_pages):
    """Hide the QR codes of the question pages (one-page documents, modified in place).

    A page with a /Rotate attribute (a sideways scan) is first made upright.
    1. Main: cover_qr_codes_with_gray_squares of process_student_answers, on all the pages.
    2. Check: look at the four corners of each page again (find_qr_codes).
    3. Fallback, only for the pages where a QR code is still visible (the teacher's
       detection finds nothing in printed pdfs): grey squares over the detected
       codes and over the four corners (black_out_corners).
    """
    for page_document in question_pages:
        page_document[0].remove_rotation()  # a /Rotate page is drawn on unrotated coordinates, away from the codes
    cover_qr_codes_with_gray_squares(question_pages)
    for page_document in question_pages:
        boxes = find_qr_codes(page_document[0])
        if boxes:
            cover_boxes(page_document, boxes)
            black_out_corners(page_document)


def split_scan(data):
    """Find the resolution sheets of a scanned pdf; reject unreadable pdfs.

    The QR code of every page is "<sheet id>:<page>" (page 1 = instructions),
    so the pages are placed by it, wherever they are in the PDF. The usable
    sheets come back as (position, sheet value, [4 question pngs]) in a
    list, followed by a list of strings describing everything else.
    """
    try:
        document = pymupdf.open(stream=data, filetype="pdf")
    except Exception:
        raise InvalidPdfError("The file is not a readable PDF.")
    if not document.is_pdf:
        document.close()
        raise InvalidPdfError("The file is not a readable PDF.")

    pages = []
    try:
        if document.needs_pass or document.is_encrypted:
            raise InvalidPdfError("The PDF is encrypted or password protected.")
        if document.page_count == 0:
            raise InvalidPdfError("The PDF is empty.")

        pages = split_pdf_into_pages(document)
        labels = []
        for page_document in pages:
            value = read_qr_value(page_document[0])
            labels.append(parse_qr_value(value) if value else None)
        groups, problems = group_pages(labels)

        result = []
        for position, group in enumerate(groups, start=1):
            found = sheet_problems(group)
            if found:
                problems.extend(found)
                continue
            question_pages = [pages[group["pages"][number][0] - 1] for number in range(2, SHEET_PAGES + 1)]
            cover_qr_codes(question_pages)
            result.append((position, group["value"], [page_png(q) for q in question_pages]))
        return result, problems
    except ScanError:
        raise
    except Exception as e:
        raise InvalidPdfError("The PDF could not be processed (damaged file?): %s" % e)
    finally:
        document.close()
        for page_document in pages:
            page_document.close()
