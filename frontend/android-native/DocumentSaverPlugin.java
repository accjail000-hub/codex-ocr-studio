package pe.codexdigital.ocrstudio;

import android.app.Activity;
import android.content.Intent;
import android.net.Uri;
import android.util.Base64;
import androidx.activity.result.ActivityResult;
import com.getcapacitor.JSObject;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.ActivityCallback;
import com.getcapacitor.annotation.CapacitorPlugin;
import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.security.MessageDigest;
import java.util.Locale;

@CapacitorPlugin(name = "DocumentSaver")
public class DocumentSaverPlugin extends Plugin {
    private Uri destination;
    private OutputStream pendingOutput;
    private MessageDigest digest;
    private String expectedSha256;
    private int expectedSize;
    private int writtenBytes;

    @PluginMethod
    public void saveDocument(PluginCall call) {
        String filename = call.getString("filename");
        String mimeType = call.getString("mimeType");
        expectedSha256 = call.getString("expectedSha256");
        Integer size = call.getInt("expectedSize");
        if (filename == null || filename.trim().isEmpty() || mimeType == null ||
            expectedSha256 == null || size == null || size < 0) {
            call.reject("Faltan datos para guardar el documento.");
            return;
        }
        expectedSize = size;
        writtenBytes = 0;
        destination = null;
        try {
            digest = MessageDigest.getInstance("SHA-256");
            Intent intent = new Intent(Intent.ACTION_CREATE_DOCUMENT);
            intent.addCategory(Intent.CATEGORY_OPENABLE);
            intent.setType(mimeType);
            intent.putExtra(Intent.EXTRA_TITLE, filename);
            startActivityForResult(call, intent, "handleSaveDocument");
        } catch (Exception exception) {
            call.reject("No se pudo abrir el selector para guardar: " + exception.getMessage(), exception);
        }
    }

    @ActivityCallback
    private void handleSaveDocument(PluginCall call, ActivityResult result) {
        if (call == null) return;
        if (result == null || result.getResultCode() != Activity.RESULT_OK ||
            result.getData() == null || result.getData().getData() == null) {
            call.reject("Guardado cancelado por el usuario.");
            return;
        }
        try {
            destination = result.getData().getData();
            pendingOutput = getContext().getContentResolver().openOutputStream(destination, "w");
            if (pendingOutput == null) throw new IllegalStateException("Android no pudo abrir el destino.");
            JSObject response = new JSObject();
            response.put("ready", true);
            response.put("uri", destination.toString());
            call.resolve(response);
        } catch (Exception exception) {
            closePending();
            call.reject("No se pudo crear el archivo: " + exception.getMessage(), exception);
        }
    }

    @PluginMethod
    public synchronized void writeChunk(PluginCall call) {
        String encoded = call.getString("data");
        if (pendingOutput == null || digest == null || encoded == null) {
            call.reject("La sesión de guardado no está activa.");
            return;
        }
        try {
            byte[] bytes = Base64.decode(encoded, Base64.NO_WRAP);
            if (writtenBytes + bytes.length > expectedSize) {
                throw new IllegalStateException("Se recibieron más bytes de los esperados.");
            }
            pendingOutput.write(bytes);
            digest.update(bytes);
            writtenBytes += bytes.length;
            JSObject result = new JSObject();
            result.put("writtenBytes", writtenBytes);
            call.resolve(result);
        } catch (Exception exception) {
            closePending();
            call.reject("Error al escribir el bloque: " + exception.getMessage(), exception);
        }
    }

    @PluginMethod
    public synchronized void finishDocument(PluginCall call) {
        if (pendingOutput == null || destination == null || digest == null) {
            call.reject("No hay un documento pendiente de finalizar.");
            return;
        }
        try {
            if (writtenBytes != expectedSize) {
                throw new IllegalStateException("El tamaño escrito no coincide con el archivo original.");
            }
            String actualHash = toHex(digest.digest());
            if (!actualHash.equalsIgnoreCase(expectedSha256)) {
                throw new IllegalStateException("La integridad del archivo no coincide.");
            }
            pendingOutput.flush();
            pendingOutput.close();
            pendingOutput = null;

            MessageDigest verification = MessageDigest.getInstance("SHA-256");
            int verifiedSize = 0;
            try (InputStream input = getContext().getContentResolver().openInputStream(destination)) {
                if (input == null) throw new IllegalStateException("No se pudo reabrir el archivo guardado.");
                byte[] buffer = new byte[16384];
                int count;
                while ((count = input.read(buffer)) != -1) {
                    verification.update(buffer, 0, count);
                    verifiedSize += count;
                }
            }
            if (verifiedSize != expectedSize || !toHex(verification.digest()).equalsIgnoreCase(expectedSha256)) {
                throw new IllegalStateException("La verificación posterior al guardado no coincide.");
            }
            JSObject response = new JSObject();
            response.put("saved", true);
            response.put("uri", destination.toString());
            response.put("bytes", verifiedSize);
            response.put("sha256", expectedSha256);
            call.resolve(response);
        } catch (Exception exception) {
            closePending();
            call.reject("No se pudo verificar el archivo guardado: " + exception.getMessage(), exception);
        } finally {
            digest = null;
        }
    }

    private String toHex(byte[] bytes) {
        StringBuilder value = new StringBuilder();
        for (byte item : bytes) value.append(String.format(Locale.ROOT, "%02x", item & 0xff));
        return value.toString();
    }


    @PluginMethod
    public synchronized void cancelSave(PluginCall call) {
        closePending();
        destination = null;
        expectedSha256 = null;
        expectedSize = 0;
        writtenBytes = 0;
        call.resolve();
    }

    private void closePending() {
        try { if (pendingOutput != null) pendingOutput.close(); } catch (Exception ignored) {}
        pendingOutput = null;
        digest = null;
    }
}
