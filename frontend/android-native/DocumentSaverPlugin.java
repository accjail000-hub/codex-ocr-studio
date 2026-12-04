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

import java.io.OutputStream;
import java.io.InputStream;
import java.io.ByteArrayOutputStream;
import java.security.MessageDigest;
import java.util.Locale;

@CapacitorPlugin(name = "DocumentSaver")
public class DocumentSaverPlugin extends Plugin {
    @PluginMethod
    public void saveDocument(PluginCall call) {
        String filename = call.getString("filename");
        String mimeType = call.getString("mimeType");
        String encoded = call.getString("data");
        String expectedSha256 = call.getString("expectedSha256");
        Integer expectedSize = call.getInt("expectedSize");

        if (filename == null || filename.trim().isEmpty()
                || mimeType == null || mimeType.trim().isEmpty()
                || encoded == null || encoded.isEmpty()
                || expectedSha256 == null || expectedSize == null) {
            call.reject("Faltan datos para guardar el documento.");
            return;
        }

        try {
            byte[] bytes = Base64.decode(encoded, Base64.NO_WRAP);
            verifyPayload(bytes, expectedSize, expectedSha256);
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
        if (result == null || result.getResultCode() != Activity.RESULT_OK
                || result.getData() == null || result.getData().getData() == null) {
            call.reject("Guardado cancelado por el usuario.");
            return;
        }

        Uri destination = result.getData().getData();
        String encoded = call.getString("data");
        Integer expectedSize = call.getInt("expectedSize");
        String expectedSha256 = call.getString("expectedSha256");
        try {
            byte[] bytes = Base64.decode(encoded, Base64.NO_WRAP);
            verifyPayload(bytes, expectedSize, expectedSha256);
            try (OutputStream output = getContext().getContentResolver().openOutputStream(destination, "w")) {
                if (output == null) throw new IllegalStateException("Android no pudo abrir el destino seleccionado.");
                output.write(bytes);
                output.flush();
            }
            try (InputStream input = getContext().getContentResolver().openInputStream(destination)) {
                if (input == null) throw new IllegalStateException("No se pudo verificar el archivo guardado.");
                ByteArrayOutputStream saved = new ByteArrayOutputStream();
                byte[] buffer = new byte[8192];
                int count;
                while ((count = input.read(buffer)) != -1) saved.write(buffer, 0, count);
                verifyPayload(saved.toByteArray(), expectedSize, expectedSha256);
            }
            JSObject response = new JSObject();
            response.put("saved", true);
            response.put("uri", destination.toString());
            response.put("bytes", expectedSize);
            response.put("sha256", expectedSha256);
            call.resolve(response);
        } catch (Exception exception) {
            call.reject("No se pudo escribir el archivo en la ubicación seleccionada: " + exception.getMessage(), exception);
        }
    }

    private void verifyPayload(byte[] bytes, Integer expectedSize, String expectedSha256) throws Exception {
        if (expectedSize == null || bytes.length != expectedSize) {
            throw new IllegalStateException("El tamaño del archivo cambió durante la transferencia.");
        }
        byte[] digest = MessageDigest.getInstance("SHA-256").digest(bytes);
        StringBuilder actual = new StringBuilder();
        for (byte value : digest) actual.append(String.format(Locale.ROOT, "%02x", value & 0xff));
        if (!actual.toString().equalsIgnoreCase(expectedSha256)) {
            throw new IllegalStateException("La integridad binaria del archivo no coincide. No se guardó un documento alterado.");
        }
    }
}
