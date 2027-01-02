"""Fast pure-NumPy <canvas> seat-map extractor for BookMyShow/District/PVR/INOX seat layouts."""

from __future__ import annotations

from typing import Any

import numpy as np
from PIL import ImageGrab

_SEAT_WINDOW_HINTS = ("bookmyshow", "seat", "ticket", "district", "paytm", "inox", "pvr", "cinepolis", "showtimes")


def is_seat_map_window(title: str) -> bool:
    low = str(title or "").lower()
    return any(k in low for k in _SEAT_WINDOW_HINTS)


def extract_canvas_seat_rows(img=None) -> list[dict[str, Any]]:
    """Extract normalized (0..1000) seat-row Y coords, available seat X coords, and adjacent pair_x/triple_x runs."""
    try:
        raw_img = img.convert("RGB") if img is not None else ImageGrab.grab().convert("RGB")
        w, h = raw_img.size
        if w < 300 or h < 200:
            return []
        arr = np.asarray(raw_img)
        y0, y1 = int(h * 0.24), int(h * 0.90)
        sub = arr[y0:y1, int(w * 0.12):int(w * 0.56)]
        # Available seats on BookMyShow are outlined/filled green; sold seats are neutral light gray.
        g_px = (sub[:, :, 1].astype(int) - np.maximum(sub[:, :, 0], sub[:, :, 2]).astype(int)) >= 28
        s_px = (
            (np.abs(sub[:, :, 0].astype(int) - sub[:, :, 1].astype(int)) <= 8)
            & (np.abs(sub[:, :, 1].astype(int) - sub[:, :, 2].astype(int)) <= 8)
            & (sub[:, :, 0] >= 205)
            & (sub[:, :, 0] <= 240)
        )
        seat_px = g_px | s_px
        row_counts = seat_px.sum(axis=1)
        row_mask = (row_counts >= 24) & (row_counts <= int(sub.shape[1] * 0.88))
        left_band = arr[y0:y1, int(w * 0.012):int(w * 0.065)].min(axis=2)

        row_bands: list[tuple[int, int, int, bool]] = []
        i = 0
        while i < len(row_mask):
            if row_mask[i]:
                st = i
                while i < len(row_mask) and (row_mask[i] or (i + 1 < len(row_mask) and row_mask[i + 1])):
                    i += 1
                if 10 <= (i - st) <= 52:
                    has_left_lbl = int((left_band[max(0, st - 2):min(len(left_band), i + 2)] < 205).sum()) >= 4
                    row_bands.append((int(round((y0 + (st + i) // 2) * 1000 / h)), y0 + st, y0 + i, has_left_lbl))
            i += 1
        if not row_bands:
            return []

        x_left = int(w * 0.11)
        x_right = int(w * 0.92)
        per_row_raw: list[tuple[int, list[tuple[int, bool]]]] = []
        all_cx_samples: list[int] = []
        for ry_n, py0, py1, has_left_lbl in row_bands:
            band = arr[py0:py1, x_left:x_right]
            ink = band.min(axis=2) < 238
            col_ink = ink.sum(axis=0) >= 3
            boxes: list[tuple[int, bool]] = []
            j = 0
            while j < len(col_ink):
                if col_ink[j]:
                    st = j
                    while j < len(col_ink) and col_ink[j]:
                        j += 1
                    bw = j - st
                    if 10 <= bw <= 52:
                        bp = band[:, st:j]
                        gc = int(((bp[:, :, 1].astype(int) - np.maximum(bp[:, :, 0], bp[:, :, 2]).astype(int)) >= 25).sum())
                        sc = int(
                            (
                                (np.abs(bp[:, :, 0].astype(int) - bp[:, :, 1].astype(int)) <= 8)
                                & (np.abs(bp[:, :, 1].astype(int) - bp[:, :, 2].astype(int)) <= 8)
                                & (bp[:, :, 0] >= 205)
                                & (bp[:, :, 0] <= 240)
                            ).sum()
                        )
                        if gc >= 6 or sc >= 30:
                            cx_n = int(round((x_left + (st + j) / 2) * 1000 / w))
                            boxes.append((cx_n, gc >= 6))
                j += 1
            if (has_left_lbl and len(boxes) >= 1) or len(boxes) >= 5:
                per_row_raw.append((ry_n, boxes))
                for _cx_b, _ in boxes:
                    all_cx_samples.append(_cx_b)

        if not all_cx_samples:
            return []
        all_cx_samples.sort()
        col_centers: list[int] = []
        cluster: list[int] = [all_cx_samples[0]]
        for cx_v in all_cx_samples[1:]:
            if cx_v - (sum(cluster) / len(cluster)) <= 10:
                cluster.append(cx_v)
            else:
                col_centers.append(int(round(sum(cluster) / len(cluster))))
                cluster = [cx_v]
        col_centers.append(int(round(sum(cluster) / len(cluster))))

        strides = [
            col_centers[idx + 1] - col_centers[idx]
            for idx in range(len(col_centers) - 1)
            if 8 <= (col_centers[idx + 1] - col_centers[idx]) <= 65
        ]
        typ_stride = sorted(strides)[len(strides) // 2] if strides else 30
        max_adj_dx = max(42, int(round(typ_stride * 1.65)))

        out_rows: list[dict[str, Any]] = []
        for ry_n, boxes in per_row_raw:
            if not boxes:
                continue
            avail_map: dict[str, int] = {}
            avail_cols: list[tuple[int, int]] = []
            for cx_n, is_av in boxes:
                col_idx = min(range(len(col_centers)), key=lambda ci: abs(col_centers[ci] - cx_n)) + 1
                if is_av:
                    avail_map[str(col_idx)] = cx_n
                    avail_cols.append((col_idx, cx_n))
            if not avail_cols:
                continue
            avail_cols.sort(key=lambda item: item[0])
            pair_xs: list[int] = []
            triple_xs: list[int] = []
            for idx_a in range(len(avail_cols) - 1):
                c1, x1 = avail_cols[idx_a]
                c2, x2 = avail_cols[idx_a + 1]
                if c2 == c1 + 1 and 0 < (x2 - x1) <= max_adj_dx:
                    pair_xs.append(x1)
                    if idx_a + 2 < len(avail_cols):
                        c3, x3 = avail_cols[idx_a + 2]
                        if c3 == c2 + 1 and 0 < (x3 - x2) <= max_adj_dx:
                            triple_xs.append(x1)
            entry: dict[str, Any] = {"y": ry_n, "avail": avail_map}
            if pair_xs:
                entry["pair_x"] = pair_xs[:5]
            if triple_xs:
                entry["triple_x"] = triple_xs[:4]
            out_rows.append(entry)
        return out_rows[:20]
    except Exception:
        return []
