package br.com.shoppingcarpina.gestirede;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.job.JobInfo;
import android.app.job.JobParameters;
import android.app.job.JobScheduler;
import android.app.job.JobService;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.webkit.CookieManager;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.HashSet;
import java.util.Set;
import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

/** Consulta os incidentes abertos a cada 15 minutos, usando a sessão já iniciada no aplicativo. */
public class AlertJob extends JobService {
    private static final String CHANNEL = "incidentes";
    private static final int SIGN_IN = 1;
    private volatile Thread worker;

    static void schedule(Context context) {
        JobScheduler scheduler = context.getSystemService(JobScheduler.class);
        if (scheduler.getPendingJob(1) != null) return;
        scheduler.schedule(new JobInfo.Builder(1, new ComponentName(context, AlertJob.class))
                .setPeriodic(15 * 60 * 1000L).setPersisted(true).setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY).build());
    }

    @Override
    public boolean onStartJob(JobParameters params) {
        // CookieManager must be created on the main thread.
        String cookie = CookieManager.getInstance().getCookie(BuildConfig.BASE_URL);
        worker = new Thread(() -> {
            try {
                if (cookie != null && cookie.contains("sessionid=")) check(cookie);
            } catch (IOException | JSONException ignored) {
                // Without internet nothing is concluded; the next round tries again.
            }
            jobFinished(params, false);
        });
        worker.start();
        return true;
    }

    @Override
    public boolean onStopJob(JobParameters params) {
        if (worker != null) worker.interrupt();
        return false;
    }

    private void check(String cookie) throws IOException, JSONException {
        SharedPreferences memory = getSharedPreferences("avisos", MODE_PRIVATE);
        HttpURLConnection connection = (HttpURLConnection) new URL(BuildConfig.BASE_URL + "/api/v1/netcontrol/status/").openConnection();
        connection.setInstanceFollowRedirects(false);
        connection.setConnectTimeout(15000);
        connection.setReadTimeout(20000);
        connection.setRequestProperty("Cookie", cookie);
        try {
            int code = connection.getResponseCode();
            if (code == 401) {
                if (!memory.getBoolean("saiu", false)) {
                    memory.edit().putBoolean("saiu", true).apply();
                    show(SIGN_IN, "Entre novamente no GesTi Rede", "Sua sessão terminou e os avisos deste celular estão parados.");
                }
                return;
            }
            if (code != 200) return;
            JSONArray incidents = new JSONObject(read(connection.getInputStream())).getJSONArray("incidents");
            Set<String> before = memory.getStringSet("abertos", new HashSet<>()), open = new HashSet<>();
            for (int i = 0; i < incidents.length(); i++) {
                JSONObject item = incidents.getJSONObject(i);
                String id = String.valueOf(item.getLong("id"));
                open.add(id);
                if (!before.contains(id)) show(100 + (int) (item.getLong("id") % 1000000), item.getString("label") + ": " + item.getString("device"), item.optString("detail"));
            }
            NotificationManager manager = getSystemService(NotificationManager.class);
            for (String id : before) if (!open.contains(id)) manager.cancel(100 + (int) (Long.parseLong(id) % 1000000));
            manager.cancel(SIGN_IN);
            memory.edit().putStringSet("abertos", open).putBoolean("saiu", false).apply();
        } finally {
            connection.disconnect();
        }
    }

    private static String read(InputStream stream) throws IOException {
        try (InputStream in = stream; ByteArrayOutputStream out = new ByteArrayOutputStream()) {
            byte[] buffer = new byte[8192];
            for (int n; (n = in.read(buffer)) > 0; ) {
                out.write(buffer, 0, n);
                if (out.size() > 8_000_000) throw new IOException("Resposta grande demais");
            }
            return out.toString(StandardCharsets.UTF_8.name());
        }
    }

    private void show(int id, String title, String text) {
        NotificationManager manager = getSystemService(NotificationManager.class);
        manager.createNotificationChannel(new NotificationChannel(CHANNEL, "Quedas e avisos da rede", NotificationManager.IMPORTANCE_HIGH));
        Intent intent = new Intent(this, MainActivity.class).putExtra("alert", true);
        manager.notify(id, new Notification.Builder(this, CHANNEL).setSmallIcon(R.drawable.ic_alert).setColor(getColor(R.color.teal))
                .setContentTitle(title).setContentText(text).setStyle(new Notification.BigTextStyle().bigText(text))
                .setVisibility(Notification.VISIBILITY_PRIVATE).setAutoCancel(true)
                .setContentIntent(PendingIntent.getActivity(this, id, intent, PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE)).build());
    }
}
