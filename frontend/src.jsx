import React, { useEffect, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { Camera as CapacitorCamera, CameraResultType, CameraSource } from '@capacitor/camera';
import { Capacitor } from '@capacitor/core';
import { registerPlugin } from '@capacitor/core';
import { Camera, ScanText, Upload, Download, FileText, FileSpreadsheet, Plus, Trash2 } from 'lucide-react';
import * as pdfjsLib from 'pdfjs-dist';
import pdfWorker from 'pdfjs-dist/build/pdf.worker.min.mjs?url';
import './style.css';

pdfjsLib.GlobalWorkerOptions.workerSrc = pdfWorker;

const DocumentSaver = registerPlugin('DocumentSaver');

const API_URL = (import.meta.env.VITE_API_URL || 'https://codex-ocr-studio-api.onrender.com').replace(/\/$/, '');

async function downloadBlob(blob, filename) {
  if (Capacitor.isNativePlatform()) {
    // Transfer in small chunks: never create a second full-size Base64 copy of a PDF in memory.
    const buffer = await blob.arrayBuffer();
    const bytes = new Uint8Array(buffer);
    const digest = await crypto.subtle.digest('SHA-256', buffer);
    const sha256 = Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, '0')).join('');
    const mimeType = filename.toLowerCase().endsWith('.docx')
      ? 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
      : filename.toLowerCase().endsWith('.xlsx')
        ? 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        : filename.toLowerCase().endsWith('.pdf') ? 'application/pdf' : 'text/plain';
    let sessionStarted = false;
    try {
      const ready = await DocumentSaver.saveDocument({
        filename, mimeType, expectedSha256: sha256, expectedSize: bytes.length
      });
      if (!ready?.ready) throw new Error('Android no preparó el archivo para guardar.');
      sessionStarted = true;
      const transferSize = 256 * 1024;
      for (let offset = 0; offset < bytes.length; offset += transferSize) {
        const part = bytes.subarray(offset, Math.min(offset + transferSize, bytes.length));
        let binary = '';
        for (let i = 0; i < part.length; i += 0x8000) {
          binary += String.fromCharCode(...part.subarray(i, Math.min(i + 0x8000, part.length)));
        }
        await DocumentSaver.writeChunk({ data: btoa(binary) });
      }
      const result = await DocumentSaver.finishDocument();
      sessionStarted = false;
      if (!result?.saved) throw new Error('Android no confirmó el guardado íntegro del archivo.');
      return 'Archivo guardado y verificado en la ubicación seleccionada: ' + filename;
    } catch (error) {
      if (sessionStarted) {
        try { await DocumentSaver.cancelSave(); } catch {}
      }
      throw error;
    }
  }
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url; link.download = filename; link.style.display = 'none';
  document.body.appendChild(link); link.click(); link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 10000);
  return 'Descarga iniciada: ' + filename;
}

async function officeResponseBlob(response) {
  if (!response.ok) {
    let message = 'Error del servidor (' + response.status + ')';
    try { message = (await response.json()).detail || message; } catch {}
    throw new Error(message);
  }
  const payload = await response.json();
  if (payload?.integrity !== 'verified' || payload?.container !== 'zip' || !payload?.data) {
    throw new Error('El servidor no entregó un documento Office validado.');
  }
  const binary = atob(payload.data);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
  if (bytes.length !== payload.size || bytes[0] !== 0x50 || bytes[1] !== 0x4b) {
    throw new Error('El archivo recibido no conserva su estructura ZIP original.');
  }
  return new Blob([bytes], { type: payload.mime });
}
async function binaryJsonBlob(response, expectedMime) {
  if (!response.ok) {
    let message = 'Error del servidor (' + response.status + ')';
    try { message = (await response.json()).detail || message; } catch {}
    throw new Error(message);
  }
  const payload = await response.json();
  if (payload?.container !== 'base64' || payload?.integrity !== 'verified' ||
      payload?.mime !== expectedMime || typeof payload.data !== 'string') {
    throw new Error('El servidor no entregó un archivo binario validado.');
  }
  const binary = atob(payload.data);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
  if (bytes.length !== payload.size) throw new Error('El tamaño del archivo recibido no coincide.');
  const signatureOk = expectedMime === 'application/pdf'
    ? bytes[0] === 0x25 && bytes[1] === 0x50 && bytes[2] === 0x44 && bytes[3] === 0x46
    : expectedMime === 'image/png'
      ? bytes[0] === 0x89 && bytes[1] === 0x50 && bytes[2] === 0x4e && bytes[3] === 0x47
      : false;
  if (!signatureOk) throw new Error('La firma del archivo recibido es inválida.');
  if (payload.sha256) {
    const digest = await crypto.subtle.digest('SHA-256', bytes);
    const actual = Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, '0')).join('');
    if (actual !== payload.sha256) throw new Error('La verificación SHA-256 del archivo falló.');
  }
  return { blob: new Blob([bytes], { type: expectedMime }), base64: payload.data, payload };
}
async function responseBlob(response) {
  if (!response.ok) {
    let message = 'Error del servidor (' + response.status + ')';
    try { message = (await response.json()).detail || message; } catch {}
    throw new Error(message);
  }
  const blob = await response.blob();
  if (!blob.size) throw new Error('El servidor devolvió un archivo vacío.');
  return blob;
}

function App() {
  useEffect(() => {
    const boot = document.getElementById('boot-status');
    if (boot) boot.remove();
  }, []);
  useEffect(() => {
    let active = true;
    const checkApi = async () => {
      try {
        const controller = new AbortController();
        const timeout = window.setTimeout(() => controller.abort(), 90000);
        try {
          const response = await fetch(API_URL + '/health', { method: 'GET', cache: 'no-store', signal: controller.signal });
          if (!response.ok) throw new Error('HTTP ' + response.status);
          const result = await response.json();
          if (active && result.status === 'ok') setStatus('Servidor OCR conectado. Puedes reconocer tu documento.');
        } finally {
          window.clearTimeout(timeout);
        }
      } catch (error) {
        if (active) setStatus('No se pudo verificar el servidor OCR (' + API_URL + '). Comprueba tu conexión a internet e inténtalo de nuevo. Detalle: ' + (error?.name === 'AbortError' ? 'Tiempo de espera agotado' : (error?.message || 'Error de red')));
      }
    };
    checkApi();
    return () => { active = false; };
  }, []);
  const [files, setFiles] = useState([]);
  const [previews, setPreviews] = useState([]);
  const [pdfPreview, setPdfPreview] = useState('');
  const pdfCanvasRef = useRef(null);
  const [text, setText] = useState('');
  const [pdfBlocks, setPdfBlocks] = useState([]);
  const [pdfEdits, setPdfEdits] = useState({});
  const [pdfPageCount, setPdfPageCount] = useState(1);
  const [currentPdfPage, setCurrentPdfPage] = useState(1);
  const [pdfPageSize, setPdfPageSize] = useState({ width: 612, height: 792 });
  const [activePdfBlockId, setActivePdfBlockId] = useState('');
  const [format, setFormat] = useState('docx');
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState('Toma una fotografía o adjunta un documento para comenzar.');
  const file = files[0] || null;
  const isPdf = !!file && (file.type === 'application/pdf' || file.name.toLowerCase().endsWith('.pdf'));
  const preview = isPdf ? pdfPreview : (previews[0] || '');
  const canExport = !!text.trim() && !busy;
  const changedPdfBlocks = pdfBlocks.filter(block => (pdfEdits[block.id] ?? block.text) !== block.text);

  useEffect(() => {
    let cancelled = false;
    let loadingTask = null;
    const first = files[0];
    if (!first || !(first.type === 'application/pdf' || first.name.toLowerCase().endsWith('.pdf'))) {
      setPdfPreview('');
      return;
    }

    setPdfPreview('loading');
    const renderPage = async () => {
      try {
        const bytes = new Uint8Array(await first.arrayBuffer());
        loadingTask = pdfjsLib.getDocument({ data: bytes });
        const pdf = await loadingTask.promise;
        if (cancelled) return;
        setPdfPageCount(pdf.numPages);
        const pageNumber = Math.min(Math.max(1, currentPdfPage), pdf.numPages);
        const page = await pdf.getPage(pageNumber);
        const baseViewport = page.getViewport({ scale: 1 });
        const viewport = page.getViewport({ scale: 1.5 });
        setPdfPageSize({ width: baseViewport.width, height: baseViewport.height });

        const canvas = pdfCanvasRef.current;
        if (!canvas || cancelled) return;
        const context = canvas.getContext('2d', { alpha: false });
        canvas.width = Math.ceil(viewport.width);
        canvas.height = Math.ceil(viewport.height);
        await page.render({ canvasContext: context, viewport }).promise;
        if (!cancelled) setPdfPreview('pdfjs');
      } catch (error) {
        if (!cancelled) {
          setPdfPreview('');
          setStatus('No se pudo renderizar el PDF con PDF.js: ' + (error?.message || 'Error de lectura'));
        }
      }
    };
    renderPage();
    return () => {
      cancelled = true;
      if (loadingTask) loadingTask.destroy();
    };
  }, [files, currentPdfPage]);


  function addFiles(selectedFiles) {
    const incoming = Array.from(selectedFiles || []);
    if (!incoming.length) return;
    const valid = incoming.filter(item => item.type === 'application/pdf' || item.type.startsWith('image/') || /\.(pdf|jpe?g|png|webp)$/i.test(item.name));
    if (!valid.length) { setStatus('Formato no compatible. Usa PDF, JPG, PNG o WEBP.'); return; }
    setFiles(previous => [...previous, ...valid]);
    setPreviews(previous => [...previous, ...valid.map(item => URL.createObjectURL(item))]);
    setText('');
    setPdfBlocks([]);
    setPdfEdits({});
    setPdfPageCount(1);
    setCurrentPdfPage(1);
    setActivePdfBlockId('');
    setStatus(valid.length === 1 ? 'Archivo añadido. Pulsa Reconocer texto.' : valid.length + ' archivos añadidos. Pulsa Reconocer texto.');
  }

  function chooseFiles(event) {
    addFiles(event.target.files);
    event.target.value = '';
  }

  async function takePhoto() {
    if (busy) return;
    try {
      setStatus('Abriendo cámara…');
      const photo = await CapacitorCamera.getPhoto({
        quality: 92,
        width: 2400,
        correctOrientation: true,
        resultType: CameraResultType.Uri,
        source: CameraSource.Camera,
        saveToGallery: false,
        allowEditing: false
      });
      if (!photo.webPath) throw new Error('La cámara no devolvió la fotografía.');
      const response = await fetch(photo.webPath);
      if (!response.ok) throw new Error('No se pudo leer la fotografía capturada.');
      const blob = await response.blob();
      const mime = blob.type || 'image/jpeg';
      const extension = mime.includes('png') ? 'png' : 'jpg';
      const captured = new File([blob], 'codex-foto-' + (files.length + 1) + '.' + extension, { type: mime, lastModified: Date.now() });
      addFiles([captured]);
      setStatus('Fotografía capturada. Puedes añadir otra página o iniciar el reconocimiento.');
    } catch (error) {
      if (error?.message?.toLowerCase().includes('cancel')) setStatus('Captura cancelada.');
      else setStatus('No se pudo abrir la cámara: ' + (error?.message || 'Error desconocido'));
    }
  }

  function removeFile(index) {
    setFiles(previous => previous.filter((_, i) => i !== index));
    setPreviews(previous => {
      const removed = previous[index];
      if (removed) URL.revokeObjectURL(removed);
      return previous.filter((_, i) => i !== index);
    });
    setText('');
    setPdfBlocks([]);
    setPdfEdits({});
    setPdfPageCount(1);
    setCurrentPdfPage(1);
    setActivePdfBlockId('');
    setStatus('Página eliminada. Puedes continuar añadiendo documentos.');
  }

  async function recognize() {
    if (!files.length || busy) return;
    setBusy(true);
    const pageResults = [];
    try {
      for (let index = 0; index < files.length; index++) {
        const current = files[index];
        const currentIsPdf = current.type === 'application/pdf' || current.name.toLowerCase().endsWith('.pdf');
        setStatus('Analizando ' + (currentIsPdf ? 'PDF' : 'imagen') + ' ' + (index + 1) + ' de ' + files.length + '…');
        const data = new FormData();
        data.append('file', current, current.name || 'documento');
        const response = await fetch(API_URL + (currentIsPdf ? '/api/ocr/pdf' : '/api/ocr/image'), { method: 'POST', body: data });
        if (!response.ok) {
          let message = 'OCR falló (' + response.status + ')';
          try { message = (await response.json()).detail || message; } catch {}
          throw new Error('Archivo ' + (index + 1) + ': ' + message);
        }
        const result = await response.json();
        const recognized = (result.text || '').trim();
        if (!recognized) throw new Error('No se detectó texto en ' + current.name + '. Prueba con más luz, enfoca la hoja y evita sombras.');
        let pageText = recognized;
        if (Array.isArray(result.tables) && result.tables.length) {
          const tableText = result.tables.map((table, tableIndex) => {
            const rows = Array.isArray(table.rows) ? table.rows : [];
            if (!rows.length) return '';
            const width = Math.max(...rows.map(row => row.length));
            return '[Tabla ' + (tableIndex + 1) + ']\n' + rows.map(row =>
              '| ' + Array.from({ length: width }, (_, column) => String(row[column] || '').replaceAll('|', '/')).join(' | ') + ' |'
            ).join('\n');
          }).filter(Boolean).join('\n\n');
          if (tableText) pageText += '\n\n' + tableText;
        }
        pageResults.push(files.length > 1 ? '--- Página ' + (index + 1) + ' ---\\n' + pageText : pageText);
      }
      const combined = pageResults.filter(Boolean).join('\n\n');
      setText(combined);
      setStatus(combined ? 'Análisis completado · ' + files.length + ' archivo(s) · ' + combined.length + ' caracteres.' : 'No se detectó texto. Prueba con una fotografía más nítida.');
    } catch (error) {
      const detail = error?.message || 'Error de red desconocido';
      setStatus(detail === 'Failed to fetch'
        ? 'No se pudo conectar con el servidor OCR en ' + API_URL + '. Verifica internet y vuelve a intentarlo. No se recibió respuesta del servidor.'
        : 'Error de reconocimiento: ' + detail);
    } finally {
      setBusy(false);
    }
  }

  async function analyzeEditablePdf() {
    if (!isPdf || !file || busy) return;
    setBusy(true);
    setStatus('Analizando posiciones de texto y estructura del PDF…');
    try {
      const data = new FormData();
      data.append('file', file, file.name);
      const response = await fetch(API_URL + '/api/pdf/editable/analyze', { method: 'POST', body: data });
      if (!response.ok) {
        let message = 'No se pudo analizar el PDF';
        try { message = (await response.json()).detail || message; } catch {}
        throw new Error(message);
      }
      const result = await response.json();
      const allBlocks = result.pages.flatMap(page => page.blocks || []);
      setPdfBlocks(allBlocks);
      setPdfEdits({});
      setPdfPageCount(result.page_count || 1);
      setCurrentPdfPage(1);
      const firstPage = result.pages[0];
      if (firstPage) setPdfPageSize({ width: firstPage.width, height: firstPage.height });
      setActivePdfBlockId(allBlocks[0]?.id || '');
      setStatus('Análisis listo: ' + result.block_count + ' campos detectados en ' + result.page_count + ' página(s). Toca un recuadro del documento o selecciona un campo para editarlo.');
    } catch (error) {
      setStatus('Error al analizar PDF: ' + (error.message || 'Error'));
    } finally { setBusy(false); }
  }

  async function exportEditablePdf() {
    if (!file || !changedPdfBlocks.length || busy) return;
    setBusy(true);
    setStatus('Aplicando ' + changedPdfBlocks.length + ' cambio(s) sobre el diseño original…');
    try {
      const data = new FormData();
      data.append('file', file, file.name);
      data.append('edits', JSON.stringify(changedPdfBlocks.map(block => ({
        id: block.id, page: block.page, bbox: block.bbox, font_size: block.font_size,
        text: pdfEdits[block.id] ?? block.text
      }))));
      const response = await fetch(API_URL + '/api/pdf/editable/export', { method: 'POST', body: data });
      const result = await binaryJsonBlob(response, 'application/pdf');
      const message = await downloadBlob(result.blob, 'codex-pdf-editable.pdf');
      setStatus('PDF editable generado. ' + message + ' Se conservaron las páginas originales y se modificaron solo los bloques editados.');
    } catch (error) {
      setStatus('Error al exportar PDF editable: ' + (error.message || 'Error'));
    } finally { setBusy(false); }
  }

  async function convert() {
    if (!files.length || busy) return;
    setBusy(true);
    setStatus('Reconstruyendo ' + files.length + ' archivo(s) en ' + format.toUpperCase() + '…');
    const data = new FormData();
    files.forEach(item => data.append('files', item, item.name || 'documento'));
    try {
      const response = await fetch(API_URL + '/api/convert/files?format=' + format, { method: 'POST', body: data });
      const blob = await officeResponseBlob(response);
      const filename = format === 'docx' ? 'codex-documento-convertido.docx' : 'codex-documento-convertido.xlsx';
      const message = await downloadBlob(blob, filename);
      setStatus('Conversión completada. ' + message);
    } catch (error) {
      setStatus('Error de conversión/descarga: ' + (error.message || 'No se pudo generar el archivo.'));
    } finally { setBusy(false); }
  }

  async function exportEdited(target) {
    if (!text.trim() || busy) return;
    setBusy(true); setStatus('Generando ' + target.toUpperCase() + ' con el texto editado…');
    try {
      const response = await fetch(API_URL + '/api/export/' + target, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ text, title: file?.name || 'Documento editado' })
      });
      const blob = await officeResponseBlob(response);
      const filename = target === 'docx' ? 'codex-documento-editado.docx' : 'codex-documento-editado.xlsx';
      setStatus('Documento ' + target.toUpperCase() + ' generado. ' + await downloadBlob(blob, filename));
    } catch (error) { setStatus('Error al generar/descargar: ' + error.message); }
    finally { setBusy(false); }
  }

  async function exportText() {
    if (!text.trim() || busy) return;
    try {
      setStatus(await downloadBlob(new Blob([text], { type: 'text/plain;charset=utf-8' }), 'codex-texto-reconocido.txt'));
    } catch (error) { setStatus('Error al descargar TXT: ' + error.message); }
  }

  return <main>
    <header><div className="brand"><ScanText/><b>Codex OCR Studio</b></div><small>CodexDigital-Perú · BETA</small></header>
    <section className="hero"><label>OCR · DOCUMENTOS INTELIGENTES</label><h1>De escaneo<br/><em>a documento editable.</em></h1><p>Fotografía, reconoce, reconstruye y exporta documentos.</p></section>
    <section className="workspace">
      <aside><h3>01 / CAPTURAR O IMPORTAR</h3>
        <div className="capture-actions">
          <button type="button" className="camera-button" disabled={busy} onClick={takePhoto}><Camera/> Tomar fotografía</button>
          <button type="button" className="attach-button" disabled={busy} onClick={() => document.querySelector('#file').click()}><Upload/> Adjuntar archivo</button>
        </div>
        <input id="file" hidden type="file" multiple accept="image/*,.pdf,application/pdf" onChange={chooseFiles}/>
        <div className="drop" onClick={() => document.querySelector('#file').click()} role="button" tabIndex="0">
          <Upload/><b>{files.length ? files.length + ' archivo(s) seleccionados' : 'Seleccionar imágenes o PDF'}</b><small>JPG · PNG · WEBP · PDF</small>
        </div>
        {files.length > 0 && <div className="page-list">
          {files.map((item, index) => <div className="page-item" key={previews[index] || index}>
            <span>{index + 1}. {item.name}</span><button type="button" aria-label="Eliminar página" onClick={() => removeFile(index)}><Trash2 size={16}/></button>
          </div>)}
          <button type="button" className="add-page" disabled={busy} onClick={takePhoto}><Plus size={16}/> Añadir otra página con cámara</button>
        </div>}
        <button className="primary" disabled={!files.length || busy} onClick={recognize}>{busy ? 'Procesando…' : 'Reconocer documento'}</button>
        {isPdf && <div className="convert-panel pdf-edit-panel">
          <h4>PDF editable · conservar diseño</h4>
          <p>Detecta textos y números en su posición original. Corrige solo lo necesario y descarga un PDF con las páginas y distribución conservadas.</p>
          <button type="button" className="convert" disabled={busy} onClick={analyzeEditablePdf}>{pdfBlocks.length ? 'Volver a analizar PDF' : 'Analizar PDF editable'}</button>
          {pdfBlocks.length > 0 && <button type="button" className="convert" disabled={busy || !changedPdfBlocks.length} onClick={exportEditablePdf}>Aplicar {changedPdfBlocks.length} cambio(s) y descargar PDF</button>}
          <small className="pdf-note">Los PDF escaneados se procesan con OCR. Revisa el resultado antes de usarlo.</small>
        </div>}
        <div className="convert-panel"><h4>Convertir PDF e imágenes</h4><p>Convierte archivos PDF, fotografías y escaneos directamente a Word o Excel editable. No necesitas reconocerlos primero.</p>
          <div className="format-options">
            <button type="button" className={format === 'docx' ? 'format active' : 'format'} onClick={() => setFormat('docx')}><FileText size={18}/> Word</button>
            <button type="button" className={format === 'xlsx' ? 'format active' : 'format'} onClick={() => setFormat('xlsx')}><FileSpreadsheet size={18}/> Excel</button>
          </div>
          <button className="convert" disabled={!files.length || busy} onClick={convert}>{`Convertir y descargar ${format.toUpperCase()}`}</button>
        </div>
        <p className="status" aria-live="polite">{status}</p>
      </aside>
      <article><h3>02 / VISTA Y EDICIÓN</h3>
        {isPdf ? <div className="pdf-viewer">
          <div className="pdf-page-toolbar">
            <button type="button" disabled={currentPdfPage <= 1 || busy} onClick={() => setCurrentPdfPage(page => Math.max(1, page - 1))}>‹ Anterior</button>
            <span>Página {currentPdfPage} de {pdfPageCount}</span>
            <button type="button" disabled={currentPdfPage >= pdfPageCount || busy} onClick={() => setCurrentPdfPage(page => Math.min(pdfPageCount, page + 1))}>Siguiente ›</button>
          </div>
          <div className="pdf-page-frame" style={{ aspectRatio: pdfPageSize.width + ' / ' + pdfPageSize.height }}>
            <canvas ref={pdfCanvasRef} aria-label={'Página ' + currentPdfPage + ' renderizada con PDF.js'} />
            {pdfPreview === 'loading' && <span className="pdf-loading">Cargando página PDF…</span>}
            {pdfBlocks.filter(block => block.page === currentPdfPage).map(block => {
              const [x0, y0, x1, y1] = block.bbox;
              const selected = activePdfBlockId === block.id;
              return <button type="button" key={block.id}
                className={selected ? 'pdf-hitbox selected' : 'pdf-hitbox'}
                style={{ left: (x0 / pdfPageSize.width * 100) + '%', top: (y0 / pdfPageSize.height * 100) + '%', width: ((x1 - x0) / pdfPageSize.width * 100) + '%', height: ((y1 - y0) / pdfPageSize.height * 100) + '%' }}
                aria-label={'Editar: ' + block.text}
                title={block.text}
                onClick={() => setActivePdfBlockId(block.id)}
              />
            })}
          </div>
          {pdfBlocks.length > 0 && <p className="pdf-canvas-help">Toca un recuadro azul sobre el documento para seleccionar el texto que deseas modificar.</p>}
        </div> : <div className="preview">{preview ? <img src={preview} alt="Documento fotografiado o seleccionado"/> : 'La vista previa aparecerá aquí'}</div>}
        {pdfBlocks.length > 0 && <div className="pdf-block-editor">
          <div className="pdf-block-heading"><b>03 / EDITOR DE TEXTO DEL PDF</b><small>{pdfBlocks.length} campos detectados · {changedPdfBlocks.length} modificados</small></div>
          {pdfBlocks.filter(block => block.page === currentPdfPage).map((block, index) => <label className={activePdfBlockId === block.id ? 'pdf-block selected' : 'pdf-block'} key={block.id} onClick={() => setActivePdfBlockId(block.id)}>
            <span>Pág. {block.page} · Campo {index + 1} · {block.source === 'ocr' ? 'OCR' : 'Texto PDF'}</span>
            <textarea rows={2} value={pdfEdits[block.id] ?? block.text}
              onFocus={() => setActivePdfBlockId(block.id)}
              onChange={event => setPdfEdits(previous => ({ ...previous, [block.id]: event.target.value }))}
            />
          </label>)}
          <button type="button" className="convert" disabled={busy || !changedPdfBlocks.length} onClick={exportEditablePdf}>Guardar cambios en PDF</button>
        </div>}
        <textarea value={text} onChange={event => setText(event.target.value)} placeholder="El texto reconocido aparecerá aquí…"/>
        <h4 className="export-heading">Exportar texto reconocido y corregido</h4>
        <p className="hint">Estos botones generan un archivo nuevo a partir del texto que aparece en el editor. Primero debes reconocer el documento.</p>
        <div className="edited-exports">
          <button type="button" className="export" disabled={!canExport} onClick={() => exportEdited('docx')}><FileText size={16}/> Descargar Word</button>
          <button type="button" className="export" disabled={!canExport} onClick={() => exportEdited('xlsx')}><FileSpreadsheet size={16}/> Descargar Excel</button>
          <button type="button" className="export secondary" disabled={!canExport} onClick={exportText}><Download size={16}/> Descargar TXT</button>
        </div>
        <p className="hint">Puedes corregir el texto reconocido antes de exportarlo. En Android, se abrirá el selector Guardar como para elegir la carpeta del dispositivo.</p>
      </article>
    </section>
    <footer>© CodexDigital-Perú · OCR · DOCUMENTOS</footer>
  </main>;
}
class AppErrorBoundary extends React.Component {
  constructor(props) {
    super(props);
    this.state = { error: null };
  }
  static getDerivedStateFromError(error) {
    return { error };
  }
  componentDidCatch(error, info) {
    console.error('Codex OCR Studio render error:', error, info);
  }
  render() {
    if (this.state.error) {
      return <main style={{ minHeight: '100vh', padding: 28, boxSizing: 'border-box', background: '#0b111b', color: '#eaf0f7', fontFamily: 'system-ui,Arial' }}>
        <h2 style={{ color: '#c8f36b' }}>Codex OCR Studio</h2>
        <p>No se pudo iniciar la interfaz. Este es el error detectado:</p>
        <pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', color: '#ffb4b4', background: '#121c2a', padding: 16, borderRadius: 10 }}>{String(this.state.error?.stack || this.state.error?.message || this.state.error)}</pre>
      </main>;
    }
    return this.props.children;
  }
}
const rootElement = document.getElementById('root');
if (!rootElement) {
  throw new Error('No se encontró el contenedor principal de la aplicación (#root).');
}
createRoot(rootElement).render(<AppErrorBoundary><App /></AppErrorBoundary>);
