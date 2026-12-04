import type {CapacitorConfig} from '@capacitor/cli';

const config: CapacitorConfig = {
  appId: 'pe.codexdigital.ocrstudio',
  appName: 'Codex OCR Studio',
  webDir: 'dist',
  plugins: {
    // Route remote fetch() calls through Android's native HTTP stack.
    // This avoids WebView CORS/network restrictions when uploading OCR files.
    CapacitorHttp: {
      enabled: true
    }
  }
};

export default config;
