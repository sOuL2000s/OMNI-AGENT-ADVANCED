package ai.omni.agent;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.content.SharedPreferences;
import android.net.Uri;
import android.os.Bundle;
import android.view.KeyEvent;
import android.webkit.PermissionRequest;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.EditText;
import android.widget.Toast;

/**
 * Thin shell around the Omni web UI. Omni runs on a computer, server or in Termux;
 * this app is the native front door to it. The address is asked once; change it
 * from the "Change server address" link on the error page or with the Menu key.
 */
public class MainActivity extends Activity {
    private static final String PREFS = "omni", KEY = "server";
    private static final int PICK = 7, MIC = 8;
    private WebView web;
    private ValueCallback<Uri[]> chooser;
    private PermissionRequest micRequest;

    @Override protected void onCreate(Bundle b) {
        super.onCreate(b);
        web = new WebView(this);
        setContentView(web);
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setMediaPlaybackRequiresUserGesture(false);
        web.setWebViewClient(new WebViewClient() {
            @Override public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest r) {
                Uri u = r.getUrl();
                if ("omni".equals(u.getScheme())) {
                    if ("server".equals(u.getHost())) askServer();
                    else if (saved() != null) web.loadUrl(saved());
                    return true;
                }
                String saved = saved();
                if (saved != null && u.toString().startsWith(saved.replaceAll("\\?.*$", "").replaceAll("/+$", ""))) return false;
                if ("http".equals(u.getScheme()) || "https".equals(u.getScheme())) {
                    if (saved != null && Uri.parse(saved).getAuthority().equals(u.getAuthority())) return false;
                    startActivity(new Intent(Intent.ACTION_VIEW, u));
                    return true;
                }
                return false;
            }
            @Override public void onReceivedError(WebView v, WebResourceRequest r, WebResourceError e) {
                if (r.isForMainFrame()) {
                    v.loadData("<body style='font-family:sans-serif;background:#0e1013;color:#e8eaed;padding:28px'>"
                        + "<h2>Can't reach Omni</h2><p>Is it running? Start it with <code>omni-ui</code> and check the address.</p>"
                        + "<p><a style='color:#3cd6bf' href='omni://server'>Change server address</a> · "
                        + "<a style='color:#3cd6bf' href='omni://retry'>Retry</a></p></body>", "text/html", "utf-8");
                }
            }
        });
        web.setWebChromeClient(new WebChromeClient() {
            /** Voice typing: only the saved Omni address may use the microphone, and only the microphone. */
            @Override public void onPermissionRequest(PermissionRequest r) {
                String saved = saved();
                boolean mine = saved != null && Uri.parse(saved).getAuthority().equals(r.getOrigin().getAuthority());
                boolean mic = java.util.Arrays.asList(r.getResources()).contains(PermissionRequest.RESOURCE_AUDIO_CAPTURE);
                if (!mine || !mic) { r.deny(); return; }
                if (checkSelfPermission(android.Manifest.permission.RECORD_AUDIO) == android.content.pm.PackageManager.PERMISSION_GRANTED) {
                    r.grant(new String[]{PermissionRequest.RESOURCE_AUDIO_CAPTURE});
                } else { micRequest = r; requestPermissions(new String[]{android.Manifest.permission.RECORD_AUDIO}, MIC); }
            }

            @Override public boolean onShowFileChooser(WebView v, ValueCallback<Uri[]> cb, FileChooserParams p) {
                if (chooser != null) chooser.onReceiveValue(null);
                chooser = cb;
                try { startActivityForResult(p.createIntent(), PICK); } catch (Exception e) { chooser = null; return false; }
                return true;
            }
        });
        if (saved() == null) askServer(); else web.loadUrl(saved());
    }

    private String saved() { return getSharedPreferences(PREFS, MODE_PRIVATE).getString(KEY, null); }

    private void askServer() {
        final EditText t = new EditText(this);
        t.setHint("http://192.168.1.20:8780/?token=...");
        t.setText(saved() == null ? "http://127.0.0.1:8780/?token=" : saved());
        new AlertDialog.Builder(this)
            .setTitle("Omni server link")
            .setMessage("Paste the link printed by `omni-ui` (Termux on this phone, or your computer/server).")
            .setView(t).setCancelable(saved() != null)
            .setPositiveButton("Connect", (d, w) -> {
                String u = t.getText().toString().trim();
                if (!u.startsWith("http")) u = "http://" + u;
                getSharedPreferences(PREFS, MODE_PRIVATE).edit().putString(KEY, u).apply();
                web.loadUrl(u);
            }).show();
    }

    @Override protected void onActivityResult(int req, int res, Intent data) {
        if (req == PICK && chooser != null) {
            chooser.onReceiveValue(WebChromeClient.FileChooserParams.parseResult(res, data));
            chooser = null;
        }
    }

    @Override public void onRequestPermissionsResult(int req, String[] perms, int[] got) {
        if (req != MIC || micRequest == null) return;
        if (got.length > 0 && got[0] == android.content.pm.PackageManager.PERMISSION_GRANTED)
            micRequest.grant(new String[]{PermissionRequest.RESOURCE_AUDIO_CAPTURE});
        else micRequest.deny();
        micRequest = null;
    }

    @Override public boolean onKeyDown(int code, KeyEvent e) {
        if (code == KeyEvent.KEYCODE_BACK && web.canGoBack()) { web.goBack(); return true; }
        if (code == KeyEvent.KEYCODE_MENU) { askServer(); return true; }
        return super.onKeyDown(code, e);
    }
}
