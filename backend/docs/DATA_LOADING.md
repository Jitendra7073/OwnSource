# Local document loading

Image processing is OFF by default. Run `python main.py --process-images` to
include standalone images and embedded figure OCR/descriptions. Default mode
still extracts document text, tables, and OCR from scanned PDF pages; it skips
the separate figure-processing loop and does not load the image-description model.

Put source files in `data/` (subfolders work), install `requirements.txt` in a
compatible Python environment, and run `python main.py`.

The loader supports PDF, DOCX, PPTX, XLSX, HTML/XHTML, Markdown, CSV,
AsciiDoc, EPUB, ODT/ODS/ODP, EML/MSG, VTT, PNG/JPEG/TIFF/BMP/WebP.
TXT, logs, JSON/JSONL, YAML and XML are read as UTF-8 text rather than
interpreted as specialized document schemas. Hidden files are ignored.
Unsupported, corrupt and empty files are reported. A wholly unreadable
folder stops before embeddings or a Gemini request.

Docling extracts structured content into Markdown, including headings, lists
and tables. It uses local OCR for scans and images. Exposed embedded figures
and standalone images also receive local SmolVLM descriptions, explicitly
labelled as AI-generated. Source, format, figure and available page metadata
are preserved through chunking. Multi-page TIFF frames are processed individually.

Model files download on first use; document parsing, OCR and image descriptions
then run locally. Gemini still handles final answers as before. Models are
reused within a run; results are not cached across runs.

Limitations:
- No parser supports every file format. Legacy DOC/XLS/PPT/RTF, Apple iWork,
  archives, audio and video are not enabled here. Export to PDF or a supported
  modern Office format first.
- Embedded images are processed when the parser exposes their image data.
  Missing picture data is reported; linked/remote images are not downloaded
  deliberately by this loader. Export Office drawings/charts to PDF when their
  visual representation is not exposed as a picture.
- Markdown preserves useful semantic structure, not exact fonts, colors or
  page layout. Existing character chunking can split large tables.
- OCR and the small local vision model can misread labels, numbers and complex
  charts. Image descriptions are interpretations, not verified table values.
- First-run model downloads and CPU OCR/vision can take time and memory.
- The existing answer prompt still says "transcript context"; augmentation,
  retrieval, embeddings and generation settings were not changed.

This workspace's existing `venv312` points to a missing Python 3.12 executable.
Restore that interpreter or create a working Python 3.12 environment before
installing dependencies. The available Python 3.15 is not a substitute for a
verified compatible ML environment.
