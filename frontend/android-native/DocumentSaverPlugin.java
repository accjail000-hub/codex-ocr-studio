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

@CapacitorPlugin(name = "DocumentSaver")
public class DocumentSaverPlugin extends Plugin {
    @PluginMethod
    public void saveDocument(PluginCall call) {
        String filename = call.getString("filename");
        String mimeType = call.getString("mimeType");
        String encoded = call.getString("data");

        if (filename == null || filename.trim().isEmpty()
                || mimeType == null || mimeType.trim().isEmpty()
                || encoded == null || encoded.isEmpty()) {
            call.reject("Faltan datos para guardar el documento.");
            return;
        }

        try {
            byte[] bytes = Base64.decode(encoded, Base64.DEFAULT);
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
        try {
            byte[] bytes = Base64.decode(encoded, Base64.DEFAULT);
            try (OutputStream output = getContext().getContentResolver().openOutputStream(destination, "w")) {
                if (output == null) throw new IllegalStateException("Android no pudo abrir el destino seleccionado.");
                output.write(bytes);
                output.flush();
            }
            JSObject response = new JSObject();
            response.put("saved", true);
            response.put("uri", destination.toString());
            call.resolve(response);
        } catch (Exception exception) {
            call.reject("No se pudo escribir el archivo en la ubicación seleccionada: " + exception.getMessage(), exception);
        }
    }
}
