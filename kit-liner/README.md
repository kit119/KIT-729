# KIT-Liner (Kuthodaw Inscription Tipitaka-Liner & Book Page Generator)

Part of **[KIT-729](https://github.com/kit119/KIT-729)** — a digital preservation workflow for the 729 marble slab inscriptions of the Kuthodaw Pagoda (Fifth Buddhist Council Tipiṭaka, Mandalay).

`kit-liner.py` splits dense, closely packed Burmese/Pali inscription slabs into **single-line strips (`1-liner`)**, reassembles them into readable book-like pages, builds line-level index metadata, and optionally runs line-by-line OCR.

---

## Why 1-Liner Matters for Kuthodaw Inscriptions

* **Dense script & overlapping diacritics:** Kuthodaw slabs pack lines tightly with stacked consonants and upper/lower vowel signs. Straight horizontal slicing often cuts across characters; `kit-liner.py` estimates line pitch and uses Dynamic Programming (`find_seam` with turn penalty) to follow natural gaps between lines.
* **Aligned with real scholarly citation:** Burmese monks and researchers traditionally reference Kuthodaw inscriptions by **slab number and line number**. Keeping output structured as `1-liner` units and book pages preserves reading order and makes line-level verification practical.
* **Decoupled from OCR accuracy:** Line segmentation and page layout preparation remain useful as a clean data-preparation layer even when raw OCR output is noisy or requires expert Pali/Burmese post-correction.

---

## Files in This Folder (`kit-liner/`)

* `kit-liner.py` — Main Python script for slab splitting, frame removal, deskewing, DP seam line segmentation, book-page rendering, CSV indexing, and optional OCR.
* `001-A-01.JPG` — Original Kuthodaw inscription slab image.
* `001-A-01.tif` — Clean Retouched Image for use in this sample.
* `001-A-01_slab1_debug_seams.png` — Debug overlay showing detected line seams and line numbering (`L001`, `L002`, ...).
* `page_001.png` .. `page_004.png` — Sample book-style pages reconstructed from segmented lines.
* `lines_index.csv` — Index mapping `slab`, `page`, `line_in_page`, and `line_no`.
* `001-A-01-mya.txt` / `001-A-01-myanmar.txt` — Sample OCR text outputs for comparison.

---

## Requirements

* **Python packages:** `numpy`, `opencv-python`, `scipy`, `Pillow`
* **Optional (for engine `--ocr`):** [Tesseract-OCR](https://github.com/tesseract-ocr/tesseract) installed and available in `PATH` (with Burmese/Myanmar language or script data such as `script/Myanmar` or `mya` or your.traineddata).

---

## Usage Examples

### 1. Segment lines, render book pages, and save debug seams


```bash
$ python kit-liner.py 001-A-01.tif --outdir out --debug

$ python kit-liner.py 001-A-01.tif --outdir out --ocr --lang script/Myanmar --debug

$ python kit-liner.py slabs.zip --outdir out --ocr --zip-out
```


### 2. OCR Limitations

* **Pali vs. Modern Burmese models:** Standard Tesseract models (`mya` or `script/Myanmar`) are trained primarily on modern Burmese books rather than **Pali in Burmese script** with dense stacked consonants and stone-inscription orthography, which often causes vowel/consonant drift or misread syllables.
* **Weathered stone & dense line packing:** Chipped marble, surface pitting, hairline cracks, and tightly packed upper/lower diacritics can distort character shapes even after seam line splitting.
* **Non-text & decorative artifacts:** Residual arch motifs, border fragments, or line-edge noise can produce stray characters or symbols at the start/end of a line.
* **Built as a reading aid, not ground truth:** `--ocr` is best treated as a rough draft or search/review aid for Pali/Burmese readers and Sayadaws (or a starting point for human post-correction and model fine-tuning), rather than a standalone 100% accurate transcription.
- **Avoid over-splitting into characters or words by default:** Splitting tightly packed inscription lines into individual characters or words often breaks ligatures/diacritics, introduces cut artifacts, and makes OCR output worse—keeping `1-liner` strips is generally more reliable (though contributors are of course welcome to experiment).
