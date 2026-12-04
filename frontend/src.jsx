import React, { useState } from 'react';
import { createRoot } from 'react-dom/client';
import { ScanText, Upload, Download, FileText, FileSpreadsheet } from 'lucide-react';
import './style.css';

function App() {
  const [file, setFile] = useState(null);
  const [preview, setPreview] = useState('');
  const [text, setText] = useState('');
  const [format, setFormat] = useState('docx');
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState('Selecciona una imagen o PDF para comenzar.');
  const api = (import.meta.env.VITE_API_URL || 'http://localhost:8000').replace(/\/$/, '');

  function chooseFile(event) {
    const selected = event.target.files?.[0];
    if (!selected) return;
    setFile(selected);
    setPreview(URL.createObjectURL(selected));
    setText('');
    setStatus('Archivo listo. Puedes reconocer el texto o convertir el PDF.');
  }

  async function recognize() {
    if (!file) return;
    setBusy(true);
    setStatus('Analizando documento…');
    const data = new FormData();
    data.append('file', file);
    try {
      const isPdf = file.type === 'application/pdf' || file.name.toLowerCase().endsWith('.pdf');
      const response = await fetch(api + (isPdf ? '/api/ocr/pdf' : '/api/ocr/image'), { method: 'POST', body: data });
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail || 'OCR falló');
      setText(result.text || '');
      setStatus(isPdf ? 'PDF procesado · ' + result.page_count + ' páginas' : 'OCR listo · ' + (result.words?.length || 0) + ' palabras detectadas');
    } catch (error) {
      setStatus('No se pudo conectar con el OCR: ' + error.message);
    } finally {
      setBusy(false);
    }
  }

  async function convert() {
    if (!file || !(file.type === 'application/pdf' || file.name.toLowerCase().endsWith('.pdf'))) {
      setStatus('Para convertir a Word o Excel, selecciona un archivo PDF.');
      return;
    }
    setBusy(true);
    setStatus('Reconstruyendo documento ' + format.toUpperCase() + '…');
    const data = new FormData();
    data.append('file', file);
    try {
      const response = await fetch(api + '/api/convert/pdf?format=' + format, { method: 'POST', body: data });
      if (!response.ok) {
        let message = 'No se pudo convertir el PDF';
        try { message = (await response.json()).detail || message; } catch {}
        throw new Error(message);
      }
      const blob = await response.blob();
      const link = document.createElement('a');
      const url = URL.createObjectURL(blob);
      link.href = url;
      link.download = format === 'docx' ? 'codex-document-editable.docx' : 'codex-document-editable.xlsx';
      document.body.appendChild(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1500);
      setStatus('Conversión completada. Archivo ' + format.toUpperCase() + ' descargado.');
    } catch (error) {
      setStatus('Error de conversión: ' + error.message);
    } finally {
      setBusy(false);
    }
  }

  async function exportEdited(target) {
    if (!text.trim()) return;
    setBusy(true);
    setStatus('Generando archivo editable ' + target.toUpperCase() + '…');
    try {
      const response = await fetch(api + '/api/export/' + target, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ text, title: file?.name || 'Documento editado' })
      });
      if (!response.ok) {
        let message = 'No se pudo generar el archivo';
        try { message = (await response.json()).detail || message; } catch {}
        throw new Error(message);
      }
      const blob = await response.blob();
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = target === 'docx' ? 'codex-documento-editado.docx' : 'codex-documento-editado.xlsx';
      document.body.appendChild(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1500);
      setStatus('Archivo ' + target.toUpperCase() + ' generado con el texto que editaste.');
    } catch (error) {
      setStatus('Error al exportar: ' + error.message);
    } finally {
      setBusy(false);
    }
  }

  function exportText() {
    const url = URL.createObjectURL(new Blob([text], { type: 'text/plain;charset=utf-8' }));
    const link = document.createElement('a');
    link.href = url;
    link.download = 'texto-reconocido.txt';
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  const isPdf = file && (file.type === 'application/pdf' || file.name.toLowerCase().endsWith('.pdf'));
  return <main>
    <header><div className="brand"><ScanText/><b>Codex OCR Studio</b></div><small>CodexDigital-Perú · BETA</small></header>
    <section className="hero"><label>OCR · DOCUMENTOS INTELIGENTES</label><h1>De escaneo<br/><em>a documento editable.</em></h1><p>Reconoce, reconstruye y exporta contenido de imágenes y PDF.</p></section>
    <section className="workspace">
      <aside><h3>01 / IMPORTAR</h3>
        <button className="drop" onClick={() => document.querySelector('#file').click()}><Upload/><b>Seleccionar imagen o PDF</b><small>JPG · PNG · WEBP · PDF</small></button>
        <input id="file" hidden type="file" accept="image/*,.pdf,application/pdf" onChange={chooseFile}/>
        <button className="primary" disabled={!file || busy} onClick={recognize}>Reconocer texto</button>
        <div className="convert-panel"><h4>Convertir PDF</h4><p>Reconstruye el contenido en un formato que puedas editar.</p>
          <div className="format-options">
            <button className={format === 'docx' ? 'format active' : 'format'} onClick={() => setFormat('docx')}><FileText size={18}/> Word</button>
            <button className={format === 'xlsx' ? 'format active' : 'format'} onClick={() => setFormat('xlsx')}><FileSpreadsheet size={18}/> Excel</button>
          </div>
          <button className="convert" disabled={!isPdf || busy} onClick={convert}>Convertir y descargar</button>
        </div>
        <p className="status" aria-live="polite">{status}</p>
      </aside>
      <article><h3>02 / VISTA Y EDICIÓN</h3>
        <div className="preview">{preview ? (isPdf ? <iframe title="Vista previa PDF" src={preview}/> : <img src={preview} alt="Documento seleccionado"/>) : 'La vista previa aparecerá aquí'}</div>
        <textarea value={text} onChange={event => setText(event.target.value)} placeholder="El texto reconocido de la imagen o PDF aparecerá aquí…"/>
        <div className="edited-exports">
          <button className="export" disabled={!text || busy} onClick={() => exportEdited('docx')}><FileText size={16}/> Word editable</button>
          <button className="export" disabled={!text || busy} onClick={() => exportEdited('xlsx')}><FileSpreadsheet size={16}/> Excel editable</button>
          <button className="export secondary" disabled={!text} onClick={exportText}><Download size={16}/> TXT</button>
        </div>
        <p className="hint">La conversión conserva la estructura que pueda detectarse. Los PDF escaneados pueden requerir correcciones manuales tras el OCR.</p>
      </article>
    </section>
    <footer>© CodexDigital-Perú · OCR · DOCUMENTOS</footer>
  </main>;
}
createRoot(document.getElementById('root')).render(<App/>);
