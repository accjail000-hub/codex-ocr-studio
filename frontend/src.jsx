import React, { useState } from 'react';
import { createRoot } from 'react-dom/client';
import { Capacitor } from '@capacitor/core';
import { Filesystem, Directory } from '@capacitor/filesystem';
import { Share } from '@capacitor/share';
import { ScanText, Upload, Download, FileText, FileSpreadsheet } from 'lucide-react';
import './style.css';

const API_URL = (import.meta.env.VITE_API_URL || 'https://codex-ocr-studio-api.onrender.com').replace(/\/$/, '');

function blobToBase64(blob) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(new Error('No se pudo preparar el archivo para descargar.'));
    reader.onloadend = () => resolve(String(reader.result).split(',')[1]);
    reader.readAsDataURL(blob);
  });
}

async function downloadBlob(blob, filename) {
  if (Capacitor.isNativePlatform()) {
    const base64 = await blobToBase64(blob);
    const saved = await Filesystem.writeFile({
      path: filename,
      data: base64,
      directory: Directory.Cache,
      recursive: true
    });
    await Share.share({
      title: 'Descargar ' + filename,
      text: 'Archivo generado por Codex OCR Studio',
      url: saved.uri,
      dialogTitle: 'Guardar o compartir archivo'
    });
    return 'Archivo preparado. Usa el menú para guardarlo en tu dispositivo.';
  }
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  link.style.display = 'none';
  document.body.appendChild(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 10000);
  return 'Descarga iniciada: ' + filename;
}

async function responseBlob(response) {
  if (!response.ok) {
    let message = 'Error del servidor (' + response.status + ')';
    try {
      const body = await response.json();
      message = body.detail || message;
    } catch {}
    throw new Error(message);
  }
  const blob = await response.blob();
  if (!blob.size) throw new Error('El servidor devolvió un archivo vacío.');
  return blob;
}

function App() {
  const [file, setFile] = useState(null);
  const [preview, setPreview] = useState('');
  const [text, setText] = useState('');
  const [format, setFormat] = useState('docx');
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState('Selecciona una imagen o PDF para comenzar.');
  const api = API_URL;

  function chooseFile(event) {
    const selected = event.target.files?.[0];
    if (!selected) return;
    if (preview) URL.revokeObjectURL(preview);
    setFile(selected);
    setPreview(URL.createObjectURL(selected));
    setText('');
    setStatus('Archivo listo. Pulsa Reconocer texto.');
    event.target.value = '';
  }

  async function recognize() {
    if (!file || busy) return;
    setBusy(true);
    setStatus('Analizando documento…');
    const data = new FormData();
    data.append('file', file, file.name || 'imagen');
    try {
      const isPdf = file.type === 'application/pdf' || file.name.toLowerCase().endsWith('.pdf');
      const response = await fetch(api + (isPdf ? '/api/ocr/pdf' : '/api/ocr/image'), { method: 'POST', body: data });
      if (!response.ok) {
        let message = 'OCR falló (' + response.status + ')';
        try { message = (await response.json()).detail || message; } catch {}
        throw new Error(message);
      }
      const result = await response.json();
      const recognized = (result.text || '').trim();
      setText(recognized);
      if (!recognized) {
        setStatus('No se detectó texto. Prueba con una imagen más nítida o con mayor resolución.');
      } else {
        setStatus((isPdf ? 'PDF procesado · ' + result.page_count + ' páginas' : 'OCR de imagen completado') + ' · ' + recognized.length + ' caracteres.');
      }
    } catch (error) {
      setStatus('Error de reconocimiento: ' + error.message);
    } finally {
      setBusy(false);
    }
  }

  async function convert() {
    if (!file || busy) return;
    if (!(file.type === 'application/pdf' || file.name.toLowerCase().endsWith('.pdf'))) {
      setStatus('Para convertir directamente, selecciona un PDF.');
      return;
    }
    setBusy(true);
    setStatus('Convirtiendo PDF a ' + format.toUpperCase() + '…');
    const data = new FormData();
    data.append('file', file, file.name || 'documento.pdf');
    try {
      const response = await fetch(api + '/api/convert/pdf?format=' + format, { method: 'POST', body: data });
      const blob = await responseBlob(response);
      const filename = format === 'docx' ? 'codex-documento-editable.docx' : 'codex-documento-editable.xlsx';
      const message = await downloadBlob(blob, filename);
      setStatus('Conversión completada. ' + message);
    } catch (error) {
      setStatus('Error de conversión/descarga: ' + error.message);
    } finally {
      setBusy(false);
    }
  }

  async function exportEdited(target) {
    if (!text.trim() || busy) return;
    setBusy(true);
    setStatus('Generando ' + target.toUpperCase() + ' con el texto editado…');
    try {
      const response = await fetch(api + '/api/export/' + target, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ text, title: file?.name || 'Documento editado' })
      });
      const blob = await responseBlob(response);
      const filename = target === 'docx' ? 'codex-documento-editado.docx' : 'codex-documento-editado.xlsx';
      const message = await downloadBlob(blob, filename);
      setStatus('Documento ' + target.toUpperCase() + ' generado. ' + message);
    } catch (error) {
      setStatus('Error al generar/descargar: ' + error.message);
    } finally {
      setBusy(false);
    }
  }

  async function exportText() {
    if (!text.trim() || busy) return;
    try {
      const blob = new Blob([text], { type: 'text/plain;charset=utf-8' });
      const message = await downloadBlob(blob, 'codex-texto-reconocido.txt');
      setStatus(message);
    } catch (error) {
      setStatus('Error al descargar TXT: ' + error.message);
    }
  }

  const isPdf = !!file && (file.type === 'application/pdf' || file.name.toLowerCase().endsWith('.pdf'));
  const canExport = !!text.trim() && !busy;
  return <main>
    <header><div className="brand"><ScanText/><b>Codex OCR Studio</b></div><small>CodexDigital-Perú · BETA</small></header>
    <section className="hero"><label>OCR · DOCUMENTOS INTELIGENTES</label><h1>De escaneo<br/><em>a documento editable.</em></h1><p>Reconoce, reconstruye y exporta contenido de imágenes y PDF.</p></section>
    <section className="workspace">
      <aside><h3>01 / IMPORTAR</h3>
        <button className="drop" onClick={() => document.querySelector('#file').click()}><Upload/><b>{file ? file.name : 'Seleccionar imagen o PDF'}</b><small>JPG · PNG · WEBP · PDF</small></button>
        <input id="file" hidden type="file" accept="image/*,.pdf,application/pdf" onChange={chooseFile}/>
        <button className="primary" disabled={!file || busy} onClick={recognize}>{busy ? 'Procesando…' : 'Reconocer texto'}</button>
        <div className="convert-panel"><h4>Convertir PDF</h4><p>Reconstruye el contenido en un formato que puedas editar.</p>
          <div className="format-options">
            <button type="button" className={format === 'docx' ? 'format active' : 'format'} onClick={() => setFormat('docx')}><FileText size={18}/> Word</button>
            <button type="button" className={format === 'xlsx' ? 'format active' : 'format'} onClick={() => setFormat('xlsx')}><FileSpreadsheet size={18}/> Excel</button>
          </div>
          <button className="convert" disabled={!isPdf || busy} onClick={convert}>Convertir y descargar</button>
        </div>
        <p className="status" aria-live="polite">{status}</p>
      </aside>
      <article><h3>02 / VISTA Y EDICIÓN</h3>
        <div className="preview">{preview ? (isPdf ? <iframe title="Vista previa PDF" src={preview}/> : <img src={preview} alt="Documento seleccionado"/>) : 'La vista previa aparecerá aquí'}</div>
        <textarea value={text} onChange={event => setText(event.target.value)} placeholder="El texto reconocido de la imagen o PDF aparecerá aquí…"/>
        <div className="edited-exports">
          <button type="button" className="export" disabled={!canExport} onClick={() => exportEdited('docx')}><FileText size={16}/> Word editable</button>
          <button type="button" className="export" disabled={!canExport} onClick={() => exportEdited('xlsx')}><FileSpreadsheet size={16}/> Excel editable</button>
          <button type="button" className="export secondary" disabled={!canExport} onClick={exportText}><Download size={16}/> TXT</button>
        </div>
        <p className="hint">Corrige el texto antes de exportar. En Android, los archivos se abrirán en el menú para compartir o guardar.</p>
      </article>
    </section>
    <footer>© CodexDigital-Perú · OCR · DOCUMENTOS</footer>
  </main>;
}
createRoot(document.getElementById('root')).render(<App/>);
