/* PixelRead — Standalone Browser PDF Search & Hybrid OCR Engine */

if (window.pdfjsLib) {
  pdfjsLib.GlobalWorkerOptions.workerSrc =
    "https://cdnjs.cloudflare.com/ajax/libs/pdf.js/3.11.174/pdf.worker.min.js";
}

const state = {
  documents: [], // { id, name, size, pdfDoc, pageCount, processedPages, ocrPages, status, error, pages: [] }
  searchMode: "hybrid",
  currentDocId: null,
  currentPage: 1,
  zoom: 1.25,
  activeTab: "preview",
  lastQuery: "",
  paused: false,
  cancelled: false,
  processing: false,
};

const el = (id) => document.getElementById(id);

function getApiKey() {
  return (localStorage.getItem("pixelread_gemini_key") || localStorage.getItem("doculens_gemini_key") || "").trim();
}

function getGeminiModel() {
  return localStorage.getItem("pixelread_gemini_model") || localStorage.getItem("doculens_gemini_model") || "gemini-2.5-flash";
}

function formatBytes(bytes) {
  if (bytes < 1024) return bytes + " B";
  if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + " KB";
  return (bytes / (1024 * 1024)).toFixed(2) + " MB";
}

function escapeHtml(str) {
  return (str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function highlightText(text, query) {
  const safe = escapeHtml(text || "");
  if (!query || !query.trim()) return safe;
  const terms = query.trim().split(/\s+/).filter((t) => t.length > 1);
  if (!terms.length) return safe;
  const pattern = terms.map((t) => t.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|");
  return safe.replace(new RegExp(`(${pattern})`, "gi"), "<mark>$1</mark>");
}

function updateStatusBadge() {
  const badge = el("statusBadge");
  const hasKey = Boolean(getApiKey());
  if (hasKey) {
    badge.className =
      "hidden md:inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs font-medium bg-emerald-50 text-emerald-700 border border-emerald-200";
    badge.innerHTML = `<span class="w-2 h-2 rounded-full bg-emerald-500"></span>Gemini AI + Local OCR Ready`;
  } else {
    badge.className =
      "hidden md:inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs font-medium bg-amber-50 text-amber-800 border border-amber-200";
    badge.innerHTML = `<span class="w-2 h-2 rounded-full bg-amber-500"></span>Local PDF &amp; Tesseract OCR Ready`;
  }
}

async function waitWhilePaused() {
  while (state.paused && !state.cancelled) {
    await new Promise((r) => setTimeout(r, 200));
  }
}

/* ============================================================================
 * OCR Engines: Gemini Multimodal Vision OCR & Tesseract.js Local OCR
 * ========================================================================== */
async function renderPageToDataUrl(pdfDoc, pageNumber, scale = 1.8) {
  const page = await pdfDoc.getPage(pageNumber);
  const viewport = page.getViewport({ scale });
  const canvas = document.createElement("canvas");
  canvas.width = Math.floor(viewport.width);
  canvas.height = Math.floor(viewport.height);
  const ctx = canvas.getContext("2d");
  await page.render({ canvasContext: ctx, viewport }).promise;
  return canvas.toDataURL("image/png");
}

async function runGeminiVisionOcr(dataUrl) {
  const apiKey = getApiKey();
  if (!apiKey) throw new Error("No Gemini API key configured.");
  const base64 = dataUrl.split(",")[1];
  const model = getGeminiModel();
  const url = `https://generativelanguage.googleapis.com/v1beta/models/${encodeURIComponent(model)}:generateContent?key=${encodeURIComponent(apiKey)}`;

  const res = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      contents: [
        {
          parts: [
            {
              text:
                "Extract ALL visible text from this PDF page image accurately. " +
                "Preserve headings, tables, numbers, invoice amounts, dates, and labels. " +
                "Return ONLY the extracted text with no extra commentary.",
            },
            {
              inline_data: { mime_type: "image/png", data: base64 },
            },
          ],
        },
      ],
      generationConfig: { temperature: 0.1, maxOutputTokens: 4096 },
    }),
  });

  if (!res.ok) {
    throw new Error(`Gemini Vision OCR failed (HTTP ${res.status})`);
  }
  const data = await res.json();
  const parts = data?.candidates?.[0]?.content?.parts || [];
  return parts.map((p) => p.text || "").join("\n").trim();
}

async function runTesseractOcr(dataUrl) {
  if (!window.Tesseract) throw new Error("Tesseract.js failed to load.");
  const lang = el("ocrLangSelect").value || "eng";
  const result = await Tesseract.recognize(dataUrl, lang);
  return (result?.data?.text || "").trim();
}

async function runHybridOcr(pdfDoc, pageNumber, preferredEngine) {
  const engine = preferredEngine || el("ocrEngineSelect").value || "auto";
  if (engine === "none") return { text: "", engineUsed: "" };

  const dataUrl = await renderPageToDataUrl(pdfDoc, pageNumber, 1.8);

  if (engine === "gemini" || (engine === "auto" && getApiKey())) {
    try {
      const text = await runGeminiVisionOcr(dataUrl);
      if (text) return { text, engineUsed: "Gemini Vision" };
    } catch (err) {
      console.warn("Gemini Vision OCR fallback to Tesseract:", err);
      if (engine === "gemini") throw err;
    }
  }

  // Local free Tesseract.js OCR
  const text = await runTesseractOcr(dataUrl);
  return { text, engineUsed: "Tesseract.js" };
}

async function pageHasImages(page) {
  try {
    const ops = await page.getOperatorList();
    const imgOps = [
      pdfjsLib.OPS.paintImageXObject,
      pdfjsLib.OPS.paintInlineImageXObject,
      pdfjsLib.OPS.paintJpegXObject,
    ];
    return ops.fnArray.some((fn) => imgOps.includes(fn));
  } catch {
    return false;
  }
}

/* ============================================================================
 * PDF Upload & Non-Blocking Page-by-Page Indexing
 * ========================================================================== */
async function handleFiles(fileList) {
  if (!fileList || !fileList.length) return;
  const queued = [];

  for (const file of fileList) {
    if (!file.name.toLowerCase().endsWith(".pdf") && file.type !== "application/pdf") {
      alert(`Unsupported file "${file.name}". Please upload PDF files only.`);
      continue;
    }
    const arrayBuffer = await file.arrayBuffer();
    const docEntry = {
      id: "doc_" + Math.random().toString(36).slice(2, 10),
      name: file.name,
      size: file.size,
      bytes: new Uint8Array(arrayBuffer),
      pdfDoc: null,
      pageCount: 0,
      processedPages: 0,
      ocrPages: 0,
      status: "queued",
      error: "",
      pages: [],
    };
    state.documents.unshift(docEntry);
    queued.push(docEntry);
  }

  renderDocuments();
  await processQueue(queued);
}

async function processQueue(docsToProcess) {
  if (!docsToProcess.length) return;
  state.processing = true;
  state.paused = false;
  state.cancelled = false;
  el("queueControls").classList.remove("hidden");
  el("pauseBtn").textContent = "Pause";

  const selectedEngine = el("ocrEngineSelect").value;
  const deepOcr = el("deepOcrToggle").checked;

  for (const docEntry of docsToProcess) {
    if (state.cancelled) break;
    if (!state.documents.some((d) => d.id === docEntry.id)) continue;

    docEntry.status = "processing";
    renderDocuments();

    try {
      const loadingTask = pdfjsLib.getDocument({
        data: docEntry.bytes.slice(),
        disableWorker: window.location.protocol === "file:",
      });
      const pdfDoc = await loadingTask.promise;
      docEntry.pdfDoc = pdfDoc;
      docEntry.pageCount = pdfDoc.numPages;
      docEntry.pages = new Array(pdfDoc.numPages);
      renderDocuments();

      for (let p = 1; p <= pdfDoc.numPages; p++) {
        await waitWhilePaused();
        if (state.cancelled || !state.documents.some((d) => d.id === docEntry.id)) break;

        el("queueStatusText").textContent = `Indexing ${docEntry.name} (${p}/${pdfDoc.numPages})`;

        const page = await pdfDoc.getPage(p);
        const textContent = await page.getTextContent();
        const nativeText = textContent.items
          .map((item) => item.str)
          .join(" ")
          .replace(/\s+/g, " ")
          .trim();

        const hasImg = await pageHasImages(page);
        const needsOcr =
          selectedEngine !== "none" &&
          (nativeText.length < 40 || (deepOcr && hasImg));

        let ocrText = "";
        let engineUsed = "";

        if (needsOcr) {
          el("queueStatusText").textContent = `OCR scanning ${docEntry.name} (p.${p}/${pdfDoc.numPages})`;
          try {
            const ocrRes = await runHybridOcr(pdfDoc, p, selectedEngine);
            ocrText = ocrRes.text;
            engineUsed = ocrRes.engineUsed;
            if (ocrText) docEntry.ocrPages++;
          } catch (ocrErr) {
            console.warn(`OCR failed on page ${p}:`, ocrErr);
          }
        }

        const method = nativeText && ocrText ? "hybrid" : ocrText ? "ocr" : "native";
        const combinedText = [nativeText, ocrText].filter(Boolean).join("\n\n");

        docEntry.pages[p - 1] = {
          pageNumber: p,
          nativeText,
          ocrText,
          combinedText,
          hasImages: hasImg,
          method,
          ocrEngineUsed: engineUsed,
        };

        docEntry.processedPages = p;
        renderDocuments();

        // Yield to browser UI thread so large PDFs never freeze the page
        await new Promise((r) => setTimeout(r, 15));
      }

      if (!state.cancelled) {
        docEntry.status = "ready";
      } else {
        docEntry.status = "stopped";
      }
    } catch (err) {
      docEntry.status = "error";
      const msg = err?.name === "PasswordException"
        ? "Encrypted / password-protected PDF cannot be read."
        : `Could not parse PDF: ${err.message || err}`;
      docEntry.error = msg;
    }

    renderDocuments();
  }

  state.processing = false;
  el("queueControls").classList.add("hidden");
}

/* ============================================================================
 * Built-in Sample Mixed PDF Generator (Page 1 Native, Page 2 Scanned Image, Page 3 Mixed)
 * ========================================================================== */
async function generateAndLoadSamplePdf() {
  if (!window.PDFLib) {
    alert("PDF generator library is still loading. Please try again in a second.");
    return;
  }

  const btn = el("sampleBtn");
  btn.disabled = true;
  btn.textContent = "Building Sample PDF...";

  try {
    const { PDFDocument, StandardFonts, rgb } = PDFLib;
    const pdfDoc = await PDFDocument.create();
    const fontBold = await pdfDoc.embedFont(StandardFonts.HelveticaBold);
    const fontReg = await pdfDoc.embedFont(StandardFonts.Helvetica);

    // PAGE 1: Native Selectable Text
    const p1 = pdfDoc.addPage([595, 842]);
    p1.drawText("PIXELREAD - SAMPLE MIXED PDF REPORT", {
      x: 50, y: 780, size: 18, font: fontBold, color: rgb(0.12, 0.2, 0.55),
    });
    p1.drawText("Page 1: Native Selectable Text (Extracted instantly via PDF.js)", {
      x: 50, y: 755, size: 11, font: fontReg, color: rgb(0.35, 0.35, 0.4),
    });

    const p1Lines = [
      "Project Horizon - Q4 Infrastructure & Operations Summary",
      "Prepared by: Ananya Sharma, Head of Engineering",
      "Document ID: RPT-2026-Q4-8841",
      "Region: Asia-Pacific (Mumbai & Singapore Clusters)",
      "",
      "Key Highlights:",
      "1. Cloud spend dropped 18.4% after enabling hybrid native-first PDF indexing.",
      "2. Native text pages index in milliseconds without wasting OCR compute.",
      "3. Scanned pages and embedded images are automatically routed to OCR.",
      "",
      "TEST TIP: Page 2 of this PDF is a RASTERIZED SCANNED INVOICE with ZERO",
      "selectable text. Search for 'INV-90421', 'Apex Robotics', or '$14,850.00'",
      "to prove PixelRead finds text locked inside scanned images!",
    ];
    let y1 = 710;
    for (const line of p1Lines) {
      p1.drawText(line, { x: 50, y: y1, size: 11, font: fontReg, color: rgb(0.12, 0.12, 0.15) });
      y1 -= 22;
    }

    // PAGE 2: Pure Rasterized Scanned Invoice (Canvas -> PNG -> PDF Page, zero selectable text)
    const invCanvas = document.createElement("canvas");
    invCanvas.width = 1190;
    invCanvas.height = 1684;
    const ctx = invCanvas.getContext("2d");
    ctx.fillStyle = "#faf9f5";
    ctx.fillRect(0, 0, invCanvas.width, invCanvas.height);
    ctx.strokeStyle = "#334155";
    ctx.lineWidth = 4;
    ctx.strokeRect(60, 60, 1070, 1560);

    ctx.fillStyle = "#1e3a8a";
    ctx.font = "bold 44px Arial, sans-serif";
    ctx.fillText("APEX ROBOTICS & SENSORS PVT. LTD.", 100, 145);

    ctx.fillStyle = "#b91c1c";
    ctx.font = "bold 28px Arial, sans-serif";
    ctx.fillText("SCANNED TAX INVOICE (IMAGE-ONLY PAGE)", 100, 200);

    ctx.strokeStyle = "#94a3b8";
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.moveTo(100, 230);
    ctx.lineTo(1090, 230);
    ctx.stroke();

    const invLines = [
      "Invoice Number: INV-90421",
      "Invoice Date: November 18, 2026",
      "Due Date: December 18, 2026",
      "Bill To: Horizon Automation Labs, Vadodara, Gujarat",
      "",
      "ITEMIZED CHARGES:",
      "1. Industrial LiDAR Scanner Module (Qty 3) ........ $9,600.00",
      "2. Edge AI Inference Controller (Qty 2) ........... $3,800.00",
      "3. Calibration & Onsite Warranty (12 Months) ...... $1,450.00",
      "",
      "TOTAL AMOUNT DUE: $14,850.00",
      "PAYMENT STATUS: APPROVED - WIRE TRANSFER",
      "AUTHORIZATION CODE: AUTH-7721-ZX",
      "",
      "Note: Every word on this page is a flat PNG image.",
      "Standard Ctrl+F cannot find INV-90421, but OCR search can!",
    ];
    ctx.fillStyle = "#1e293b";
    ctx.font = "26px Arial, sans-serif";
    let iy = 300;
    for (const line of invLines) {
      ctx.fillText(line, 105, iy);
      iy += 60;
    }

    const invPng = await pdfDoc.embedPng(invCanvas.toDataURL("image/png"));
    const p2 = pdfDoc.addPage([595, 842]);
    p2.drawImage(invPng, { x: 0, y: 0, width: 595, height: 842 });

    // PAGE 3: Mixed Native Text + Embedded Graphic Receipt
    const p3 = pdfDoc.addPage([595, 842]);
    p3.drawText("Page 3: Mixed Native Text + Embedded Receipt Image", {
      x: 50, y: 780, size: 16, font: fontBold, color: rgb(0.1, 0.15, 0.3),
    });
    const p3Lines = [
      "This page mixes selectable PDF text at the top with an embedded image receipt below.",
      "With 'Deep Mixed-Page OCR' checked, PixelRead extracts both layers!",
      "",
      "Warehouse Manager: Rajesh Patel",
      "Dispatch Hub: Western Logistics Corridor",
    ];
    let y3 = 740;
    for (const line of p3Lines) {
      p3.drawText(line, { x: 50, y: y3, size: 11, font: fontReg, color: rgb(0.15, 0.15, 0.2) });
      y3 -= 22;
    }

    const recCanvas = document.createElement("canvas");
    recCanvas.width = 900;
    recCanvas.height = 420;
    const rctx = recCanvas.getContext("2d");
    rctx.fillStyle = "#eff6ff";
    rctx.fillRect(0, 0, 900, 420);
    rctx.strokeStyle = "#2563eb";
    rctx.lineWidth = 6;
    rctx.strokeRect(12, 12, 876, 396);
    rctx.fillStyle = "#1d4ed8";
    rctx.font = "bold 30px Arial, sans-serif";
    rctx.fillText("EMBEDDED COURIER RECEIPT (IMAGE)", 45, 75);
    rctx.fillStyle = "#0f172a";
    rctx.font = "26px Arial, sans-serif";
    rctx.fillText("Tracking ID: TRK-IND-559012", 45, 150);
    rctx.fillText("Package Weight: 18.5 KG (Fragile Optics)", 45, 210);
    rctx.fillText("Customs Code: CUST-4410-OK", 45, 270);
    rctx.fillText("Signed By: V. Desai | Verified Delivery", 45, 335);

    const recPng = await pdfDoc.embedPng(recCanvas.toDataURL("image/png"));
    p3.drawImage(recPng, { x: 55, y: 340, width: 485, height: 225 });

    const pdfBytes = await pdfDoc.save();
    const file = new File([pdfBytes], "PixelRead_Sample_Mixed_Report.pdf", {
      type: "application/pdf",
    });

    await handleFiles([file]);
  } catch (err) {
    alert("Failed to build sample PDF: " + (err.message || err));
  } finally {
    btn.disabled = false;
    btn.textContent = "+ Load Sample Mixed PDF";
  }
}

/* ============================================================================
 * Intelligent Search (Local BM25-style Keyword + Grounded Gemini AI Q&A)
 * ========================================================================== */
function localKeywordSearch(query, docFilter, sourceFilter) {
  const terms = query
    .toLowerCase()
    .split(/\s+/)
    .map((t) => t.replace(/[^a-z0-9$._-]/g, ""))
    .filter((t) => t.length >= 2);
  const rawLower = query.toLowerCase().trim();
  if (!terms.length && !rawLower) return [];

  const matches = [];
  for (const doc of state.documents) {
    if (docFilter !== "all" && doc.id !== docFilter) continue;
    for (const page of doc.pages) {
      if (!page) continue;

      let searchPool = page.combinedText || "";
      if (sourceFilter === "native") searchPool = page.nativeText || "";
      if (sourceFilter === "ocr") searchPool = page.ocrText || "";
      if (!searchPool.trim()) continue;

      const lower = searchPool.toLowerCase();
      let score = 0;
      let firstPos = -1;

      if (lower.includes(rawLower)) {
        score += 12;
        firstPos = lower.indexOf(rawLower);
      }

      for (const term of terms) {
        let idx = lower.indexOf(term);
        if (idx !== -1) {
          if (firstPos === -1 || idx < firstPos) firstPos = idx;
          let count = 0;
          while (idx !== -1 && count < 10) {
            count++;
            idx = lower.indexOf(term, idx + term.length);
          }
          score += 3 + Math.min(count, 6);
        }
      }

      if (score > 0) {
        const start = Math.max(0, firstPos - 80);
        const end = Math.min(searchPool.length, firstPos + 190);
        const snippetRaw =
          (start > 0 ? "..." : "") +
          searchPool.slice(start, end) +
          (end < searchPool.length ? "..." : "");

        matches.push({
          docId: doc.id,
          filename: doc.name,
          pageNumber: page.pageNumber,
          method: page.method,
          ocrEngineUsed: page.ocrEngineUsed,
          score,
          snippet: highlightText(snippetRaw, query),
          combinedText: page.combinedText,
        });
      }
    }
  }

  return matches.sort((a, b) => b.score - a.score).slice(0, 40);
}

async function runGeminiQa(query, candidatePages) {
  const apiKey = getApiKey();
  if (!apiKey) {
    return {
      status: "no_key",
      error:
        "Add a Gemini API key in Settings to enable AI Q&A answers. Local keyword search results are shown below.",
    };
  }

  if (!candidatePages.length) {
    return {
      status: "empty",
      answer: "No extracted document text is available yet. Upload a PDF first.",
      citations: [],
    };
  }

  const sourceMap = {};
  const blocks = candidatePages.slice(0, 8).map((p, i) => {
    const sid = `S${i + 1}`;
    sourceMap[sid] = {
      sourceId: sid,
      docId: p.docId,
      filename: p.filename,
      pageNumber: p.pageNumber,
    };
    return `[${sid}] File: ${p.filename} | Page ${p.pageNumber} (${p.method})\n${(p.combinedText || "").slice(0, 3200)}`;
  });

  const prompt =
    "You are PixelRead, an accurate PDF analyst.\n" +
    "Answer the user's question using ONLY the provided PDF excerpts.\n" +
    "Cite sources inline using [S1], [S2], etc. Quote exact numbers, invoice IDs, or names.\n\n" +
    `QUESTION:\n${query}\n\nEXCERPTS:\n${blocks.join("\n\n---\n\n")}`;

  const model = getGeminiModel();
  const url = `https://generativelanguage.googleapis.com/v1beta/models/${encodeURIComponent(model)}:generateContent?key=${encodeURIComponent(apiKey)}`;

  try {
    const res = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        contents: [{ parts: [{ text: prompt }] }],
        generationConfig: { temperature: 0.2, maxOutputTokens: 1200 },
      }),
    });

    if (!res.ok) {
      let detail = `HTTP ${res.status}`;
      try {
        const errJson = await res.json();
        if (errJson?.error?.message) detail = `API ${res.status}: ${errJson.error.message}`;
      } catch {}
      return { status: "error", error: `Could not reach Gemini AI (${detail}). Local keyword results are shown below.` };
    }

    const data = await res.json();
    const parts = data?.candidates?.[0]?.content?.parts || [];
    const answer = parts.map((p) => p.text || "").join("\n").trim();

    const cited = [];
    const re = /\[(S\d+)\]/g;
    let m;
    while ((m = re.exec(answer)) !== null) {
      if (sourceMap[m[1]] && !cited.includes(m[1])) cited.push(m[1]);
    }
    const citations = cited.length
      ? cited.map((id) => sourceMap[id])
      : Object.values(sourceMap).slice(0, 3);

    return { status: "ok", answer, citations };
  } catch (err) {
    return { status: "error", error: `Network error calling Gemini AI: ${err.message}` };
  }
}

async function handleSearch(e) {
  if (e) e.preventDefault();
  const query = el("searchInput").value.trim();
  if (!query) return;
  state.lastQuery = query;

  const docFilter = el("docFilter").value;
  const sourceFilter = el("sourceFilter").value;

  const matches = localKeywordSearch(query, docFilter, sourceFilter);
  renderSearchResults(matches, query);

  if (state.searchMode === "keyword") {
    el("aiCard").classList.add("hidden");
    return;
  }

  // Gather fallback context if user asked a broad summary question with no exact match
  let contextPages = matches;
  if (!contextPages.length) {
    contextPages = [];
    for (const doc of state.documents) {
      if (docFilter !== "all" && doc.id !== docFilter) continue;
      for (const p of doc.pages) {
        if (p && p.combinedText) {
          contextPages.push({
            docId: doc.id,
            filename: doc.name,
            pageNumber: p.pageNumber,
            method: p.method,
            combinedText: p.combinedText,
          });
        }
      }
    }
  }

  const card = el("aiCard");
  card.classList.remove("hidden");
  el("aiStatusPill").textContent = "Analyzing...";
  el("aiBody").textContent = "Reading extracted document pages...";
  el("aiCitations").innerHTML = "";

  const ai = await runGeminiQa(query, contextPages);
  renderAiCard(ai);
}

/* ============================================================================
 * UI Rendering & Interactive PDF Page Inspector
 * ========================================================================== */
function renderDocuments() {
  const list = el("docList");
  const filter = el("docFilter");
  const prevFilter = filter.value;

  el("docCountBadge").textContent = state.documents.length;
  filter.innerHTML =
    `<option value="all">All Documents (${state.documents.length})</option>` +
    state.documents.map((d) => `<option value="${d.id}">${escapeHtml(d.name)}</option>`).join("");
  if ([...filter.options].some((o) => o.value === prevFilter)) filter.value = prevFilter;

  if (!state.documents.length) {
    list.innerHTML = `<p class="text-xs text-slate-400 text-center py-8">No PDFs uploaded yet.<br />Upload a file or click <strong>Load Sample Mixed PDF</strong>.</p>`;
    return;
  }

  list.innerHTML = state.documents
    .map((doc) => {
      const pct = doc.pageCount > 0 ? Math.round((doc.processedPages / doc.pageCount) * 100) : 0;
      let badge = `<span class="text-[10px] px-2 py-0.5 rounded-full bg-emerald-50 text-emerald-700 font-semibold">Indexed</span>`;
      if (doc.status === "processing" || doc.status === "queued") {
        badge = `<span class="text-[10px] px-2 py-0.5 rounded-full bg-indigo-50 text-indigo-700 font-semibold">Indexing ${pct}%</span>`;
      } else if (doc.status === "error") {
        badge = `<span class="text-[10px] px-2 py-0.5 rounded-full bg-red-50 text-red-700 font-semibold">Error</span>`;
      } else if (doc.status === "stopped") {
        badge = `<span class="text-[10px] px-2 py-0.5 rounded-full bg-amber-50 text-amber-700 font-semibold">Stopped (${pct}%)</span>`;
      }

      return `
        <div class="p-3 rounded-xl border ${state.currentDocId === doc.id ? "border-indigo-400 bg-indigo-50/40" : "border-slate-200 bg-slate-50/50"} hover:border-indigo-300 transition">
          <div class="flex items-start justify-between gap-2">
            <button onclick="openPage('${doc.id}', 1)" class="text-left min-w-0 flex-1">
              <div class="text-xs font-semibold text-slate-800 truncate" title="${escapeHtml(doc.name)}">${escapeHtml(doc.name)}</div>
              <div class="text-[11px] text-slate-500 mt-0.5">
                ${formatBytes(doc.size)} • ${doc.pageCount || "?"} pages ${doc.ocrPages ? `• ${doc.ocrPages} OCR` : ""}
              </div>
            </button>
            <button onclick="removeDocument('${doc.id}')" title="Remove PDF" class="text-slate-400 hover:text-red-600 text-xs px-1">✕</button>
          </div>
          <div class="mt-2 flex items-center justify-between gap-2">
            ${badge}
            ${doc.pdfDoc ? `<button onclick="openPage('${doc.id}', 1)" class="text-[11px] text-indigo-600 hover:underline font-medium">Inspect</button>` : ""}
          </div>
          ${(doc.status === "processing" || doc.status === "queued") ? `
            <div class="w-full bg-slate-200 rounded-full h-1.5 mt-2 overflow-hidden">
              <div class="bg-indigo-600 h-1.5 transition-all" style="width: ${Math.max(pct, 6)}%"></div>
            </div>
          ` : ""}
          ${doc.error ? `<p class="text-[11px] text-red-600 mt-1.5">${escapeHtml(doc.error)}</p>` : ""}
        </div>
      `;
    })
    .join("");
}

function renderAiCard(ai) {
  const card = el("aiCard");
  const pill = el("aiStatusPill");
  const body = el("aiBody");
  const cites = el("aiCitations");

  if (ai.status === "ok") {
    card.className = "bg-white rounded-2xl border border-indigo-200 p-4 shadow-sm";
    pill.className = "text-[11px] font-medium px-2.5 py-0.5 rounded-full bg-indigo-50 text-indigo-700";
    pill.textContent = "Grounded Answer";
    body.className = "text-sm text-slate-800 leading-relaxed whitespace-pre-wrap";
    body.textContent = ai.answer;
    cites.innerHTML = (ai.citations || [])
      .map(
        (c) => `
          <button onclick="openPage('${c.docId}', ${c.pageNumber})"
            class="inline-flex items-center gap-1.5 text-xs px-2.5 py-1 rounded-full bg-indigo-50 hover:bg-indigo-100 text-indigo-700 border border-indigo-200 font-medium transition">
            <span>[${c.sourceId}]</span>
            <span class="max-w-[180px] truncate">${escapeHtml(c.filename)}</span>
            <span>• p.${c.pageNumber}</span>
          </button>
        `
      )
      .join("");
  } else {
    card.className = "bg-white rounded-2xl border border-amber-200 p-4 shadow-sm";
    pill.className = "text-[11px] font-medium px-2.5 py-0.5 rounded-full bg-amber-50 text-amber-800";
    pill.textContent = ai.status === "no_key" ? "API Key Optional" : "Offline / Fallback";
    body.className = "text-xs text-amber-900 leading-relaxed";
    body.innerHTML =
      escapeHtml(ai.error || ai.answer || "AI unavailable.") +
      ` <button onclick="openSettings()" class="ml-1 underline font-semibold text-indigo-700">Open Settings</button>`;
    cites.innerHTML = "";
  }
}

function renderSearchResults(matches, query) {
  el("matchCount").textContent = `${matches.length} match${matches.length === 1 ? "" : "es"}`;
  const container = el("resultsList");
  if (!matches.length) {
    container.innerHTML = `<p class="text-xs text-slate-400 text-center py-10">No exact keyword matches found for "${escapeHtml(query)}".</p>`;
    return;
  }

  container.innerHTML = matches
    .map((m) => {
      const badgeCls =
        m.method === "ocr"
          ? "bg-purple-50 text-purple-700 border-purple-200"
          : m.method === "hybrid"
          ? "bg-blue-50 text-blue-700 border-blue-200"
          : "bg-slate-100 text-slate-700 border-slate-200";
      const label =
        m.method === "ocr"
          ? `OCR (${m.ocrEngineUsed || "OCR"})`
          : m.method === "hybrid"
          ? "Hybrid (Native + OCR)"
          : "Native Text";

      return `
        <button onclick="openPage('${m.docId}', ${m.pageNumber})"
          class="w-full text-left p-3 rounded-xl border border-slate-200 hover:border-indigo-400 hover:bg-indigo-50/30 transition block">
          <div class="flex items-center justify-between gap-2 mb-1">
            <span class="text-xs font-semibold text-slate-900 truncate">${escapeHtml(m.filename)}</span>
            <span class="text-[11px] font-bold text-indigo-700 shrink-0">Page ${m.pageNumber}</span>
          </div>
          <div class="text-xs text-slate-600 leading-relaxed line-clamp-3">${m.snippet}</div>
          <div class="mt-2">
            <span class="text-[10px] px-2 py-0.5 rounded-full border font-medium ${badgeCls}">${label}</span>
          </div>
        </button>
      `;
    })
    .join("");
}

async function openPage(docId, pageNumber) {
  const doc = state.documents.find((d) => d.id === docId);
  if (!doc || !doc.pdfDoc) return;

  state.currentDocId = docId;
  state.currentPage = Math.max(1, Math.min(pageNumber, doc.pageCount));
  renderDocuments();

  el("viewerTitle").textContent = doc.name;
  el("pageIndicator").textContent = `${state.currentPage} / ${doc.pageCount}`;
  el("prevPageBtn").disabled = state.currentPage <= 1;
  el("nextPageBtn").disabled = state.currentPage >= doc.pageCount;
  el("zoomOutBtn").disabled = false;
  el("zoomInBtn").disabled = false;
  el("reocrBtn").disabled = false;
  el("copyTextBtn").classList.remove("hidden");

  // Render PDF Canvas
  const canvas = el("pdfCanvas");
  el("viewerEmpty").classList.add("hidden");
  canvas.classList.remove("hidden");

  const page = await doc.pdfDoc.getPage(state.currentPage);
  const viewport = page.getViewport({ scale: state.zoom });
  canvas.width = Math.floor(viewport.width);
  canvas.height = Math.floor(viewport.height);
  await page.render({ canvasContext: canvas.getContext("2d"), viewport }).promise;

  // Populate Extracted Text Tabs
  const pageData = doc.pages[state.currentPage - 1];
  if (pageData) {
    el("viewerMeta").textContent =
      `Page ${pageData.pageNumber} • Source: ${pageData.method}` +
      (pageData.ocrEngineUsed ? ` • OCR: ${pageData.ocrEngineUsed}` : "");
    el("tabNative").innerHTML = pageData.nativeText
      ? highlightText(pageData.nativeText, state.lastQuery)
      : "<span class='text-slate-400'>No native selectable text on this page (scanned/image-only).</span>";
    el("tabOcr").innerHTML = pageData.ocrText
      ? highlightText(pageData.ocrText, state.lastQuery)
      : "<span class='text-slate-400'>No OCR text extracted for this page yet. Click 'Re-OCR Page' to scan.</span>";
  } else {
    el("viewerMeta").textContent = `Page ${state.currentPage} (Still indexing...)`;
  }
}

async function reocrCurrentPage() {
  const doc = state.documents.find((d) => d.id === state.currentDocId);
  if (!doc || !doc.pdfDoc) return;

  const btn = el("reocrBtn");
  btn.disabled = true;
  btn.textContent = "Scanning...";
  try {
    const engine = el("ocrEngineSelect").value === "none" ? "tesseract" : el("ocrEngineSelect").value;
    const { text, engineUsed } = await runHybridOcr(doc.pdfDoc, state.currentPage, engine);
    const existing = doc.pages[state.currentPage - 1] || {
      pageNumber: state.currentPage,
      nativeText: "",
      hasImages: true,
    };
    existing.ocrText = text;
    existing.ocrEngineUsed = engineUsed;
    existing.method = existing.nativeText && text ? "hybrid" : text ? "ocr" : "native";
    existing.combinedText = [existing.nativeText, text].filter(Boolean).join("\n\n");
    doc.pages[state.currentPage - 1] = existing;
    doc.ocrPages = doc.pages.filter((p) => p && p.ocrText).length;
    await openPage(doc.id, state.currentPage);
  } catch (err) {
    alert("Re-OCR failed: " + (err.message || err));
  } finally {
    btn.disabled = false;
    btn.textContent = "↻ Re-OCR Page";
  }
}

function removeDocument(docId) {
  state.documents = state.documents.filter((d) => d.id !== docId);
  if (state.currentDocId === docId) {
    state.currentDocId = null;
    el("pdfCanvas").classList.add("hidden");
    el("viewerEmpty").classList.remove("hidden");
    el("viewerTitle").textContent = "PDF Viewer & Inspector";
    el("viewerMeta").textContent = "Select a document or search match to inspect";
    el("copyTextBtn").classList.add("hidden");
  }
  renderDocuments();
}

function openSettings() {
  el("apiKeyInput").value = getApiKey();
  el("geminiModelSelect").value = getGeminiModel();
  el("settingsModal").classList.remove("hidden");
}

/* ============================================================================
 * Event Wiring
 * ========================================================================== */
const dropZone = el("dropZone");
const fileInput = el("fileInput");

dropZone.addEventListener("click", () => fileInput.click());
fileInput.addEventListener("change", (e) => {
  handleFiles(e.target.files);
  fileInput.value = "";
});
dropZone.addEventListener("dragover", (e) => {
  e.preventDefault();
  dropZone.classList.add("dropzone-active");
});
dropZone.addEventListener("dragleave", () => dropZone.classList.remove("dropzone-active"));
dropZone.addEventListener("drop", (e) => {
  e.preventDefault();
  dropZone.classList.remove("dropzone-active");
  handleFiles(e.dataTransfer.files);
});

el("sampleBtn").addEventListener("click", generateAndLoadSamplePdf);
el("searchForm").addEventListener("submit", handleSearch);
el("reocrBtn").addEventListener("click", reocrCurrentPage);

el("pauseBtn").addEventListener("click", () => {
  state.paused = !state.paused;
  el("pauseBtn").textContent = state.paused ? "Resume" : "Pause";
});
el("cancelBtn").addEventListener("click", () => {
  state.cancelled = true;
  state.paused = false;
});

el("prevPageBtn").addEventListener("click", () => {
  if (state.currentDocId && state.currentPage > 1) openPage(state.currentDocId, state.currentPage - 1);
});
el("nextPageBtn").addEventListener("click", () => {
  if (state.currentDocId) openPage(state.currentDocId, state.currentPage + 1);
});
el("zoomOutBtn").addEventListener("click", () => {
  state.zoom = Math.max(0.6, +(state.zoom - 0.2).toFixed(2));
  if (state.currentDocId) openPage(state.currentDocId, state.currentPage);
});
el("zoomInBtn").addEventListener("click", () => {
  state.zoom = Math.min(2.6, +(state.zoom + 0.2).toFixed(2));
  if (state.currentDocId) openPage(state.currentDocId, state.currentPage);
});

el("copyTextBtn").addEventListener("click", () => {
  const doc = state.documents.find((d) => d.id === state.currentDocId);
  const p = doc?.pages?.[state.currentPage - 1];
  if (!p) return;
  navigator.clipboard.writeText(p.combinedText || "");
  el("copyTextBtn").textContent = "Copied!";
  setTimeout(() => (el("copyTextBtn").textContent = "Copy Text"), 1300);
});

document.querySelectorAll(".mode-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    state.searchMode = btn.dataset.mode;
    document.querySelectorAll(".mode-btn").forEach((b) => {
      b.className =
        b === btn
          ? "mode-btn px-3 py-1 rounded-md font-medium bg-white text-indigo-700 shadow-sm"
          : "mode-btn px-3 py-1 rounded-md font-medium text-slate-600 hover:text-slate-900";
    });
  });
});

document.querySelectorAll(".viewer-tab").forEach((btn) => {
  btn.addEventListener("click", () => {
    state.activeTab = btn.dataset.tab;
    document.querySelectorAll(".viewer-tab").forEach((b) => {
      b.className =
        b === btn
          ? "viewer-tab px-2.5 py-1 rounded-md font-medium bg-white text-slate-900 shadow-sm"
          : "viewer-tab px-2.5 py-1 rounded-md font-medium text-slate-600";
    });
    el("tabPreview").classList.toggle("hidden", state.activeTab !== "preview");
    el("tabNative").classList.toggle("hidden", state.activeTab !== "native");
    el("tabOcr").classList.toggle("hidden", state.activeTab !== "ocr");
  });
});

el("settingsBtn").addEventListener("click", openSettings);
el("closeSettingsBtn").addEventListener("click", () => el("settingsModal").classList.add("hidden"));
el("saveKeyBtn").addEventListener("click", () => {
  localStorage.setItem("pixelread_gemini_key", el("apiKeyInput").value.trim());
  localStorage.setItem("pixelread_gemini_model", el("geminiModelSelect").value);
  el("settingsModal").classList.add("hidden");
  updateStatusBadge();
});
el("clearKeyBtn").addEventListener("click", () => {
  localStorage.removeItem("pixelread_gemini_key");
  localStorage.removeItem("doculens_gemini_key");
  el("apiKeyInput").value = "";
  updateStatusBadge();
});

// Expose handlers for inline HTML buttons
window.openPage = openPage;
window.removeDocument = removeDocument;
window.openSettings = openSettings;

// Init
updateStatusBadge();
renderDocuments();
