package app.vitrail.player

import android.content.Intent
import android.os.Bundle
import android.os.SystemClock
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import android.view.View
import android.widget.Button
import android.widget.EditText
import android.widget.TextView
import androidx.appcompat.app.AppCompatActivity
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject
import android.os.Build

private const val TAG = "SignFlow/Setup"

class SetupActivity : AppCompatActivity() {

    private val scope = CoroutineScope(Dispatchers.IO + SupervisorJob())
    private val httpClient = OkHttpClient()

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_setup)
        window.addFlags(android.view.WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)

        window.decorView.systemUiVisibility = (
            View.SYSTEM_UI_FLAG_FULLSCREEN or
            View.SYSTEM_UI_FLAG_HIDE_NAVIGATION or
            View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY
        )

        val etUrl = findViewById<EditText>(R.id.etServerUrl)
        val etToken = findViewById<EditText>(R.id.etToken)
        val btnConnect = findViewById<Button>(R.id.btnConnect)
        val tvStatus = findViewById<TextView>(R.id.tvStatus)

        // Pre-fill server URL if already saved (re-registration)
        val config = PlayerConfig(this)
        if (config.backendUrl.isNotBlank()) etUrl.setText(config.backendUrl)

        btnConnect.setOnClickListener {
            val url = etUrl.text.toString().trim().trimEnd('/')
            val token = etToken.text.toString().trim()

            if (token.isEmpty()) {
                pairScreen(url, config, tvStatus, btnConnect)
                return@setOnClickListener
            }
            if (url.isEmpty()) {
                tvStatus.setTextColor(getColor(R.color.error))
                tvStatus.text = "Indiquez l’adresse du serveur."
                return@setOnClickListener
            }
            if (!token.startsWith("sfp_")) {
                tvStatus.setTextColor(getColor(R.color.error))
                tvStatus.text = "Jeton invalide. Laissez ce champ vide pour afficher un code."
                return@setOnClickListener
            }

            btnConnect.isEnabled = false
            tvStatus.setTextColor(getColor(R.color.text_secondary))
            tvStatus.text = "Connecting..."

            registerPlayer(url, token, config, tvStatus, btnConnect)
        }

        // Provisioning par intent (installeur terrain §XXIX) : l'outil CLI ADB injecte la config
        // sans piloter l'UI clavier virtuel :
        //   adb shell am start -n app.vitrail.player/.SetupActivity \
        //     -e backend_url https://cms.example.com -e token sfp_…
        // Auto-remplit + auto-enregistre. Le token sfp_ reste requis (secret d'enregistrement).
        val extraUrl = intent.getStringExtra("backend_url")?.trim()?.trimEnd('/')
        val extraToken = intent.getStringExtra("token")?.trim()
        if (!extraUrl.isNullOrEmpty() && !extraToken.isNullOrEmpty()
            && extraToken.startsWith("sfp_")) {
            etUrl.setText(extraUrl)
            etToken.setText(extraToken)
            btnConnect.isEnabled = false
            tvStatus.setTextColor(getColor(R.color.text_secondary))
            tvStatus.text = "Provisioning..."
            registerPlayer(extraUrl, extraToken, config, tvStatus, btnConnect)
        }
    }

    private fun pairScreen(server: String, config: PlayerConfig, status: TextView, connect: Button) {
        val url = server.toHttpUrlOrNull()
        val ip = url?.host?.split('.')?.mapNotNull { it.toIntOrNull() }.orEmpty()
        val local = ip.size == 4 && ip.all { it in 0..255 } && url?.host == ip.joinToString(".") &&
            (ip[0] == 10 || (ip[0] == 192 && ip[1] == 168) || (ip[0] == 172 && ip[1] in 16..31))
        if (url == null || (!url.isHttps && !(BuildConfig.DEBUG && local)) ||
            url.encodedPath != "/" || url.query != null || url.fragment != null ||
            url.username.isNotEmpty() || url.password.isNotEmpty()) {
            status.text = "Indiquez l’adresse HTTPS du serveur, sans chemin."
            return
        }
        val origin = url.toString().trimEnd('/')
        val serverInput = findViewById<EditText>(R.id.etServerUrl)
        val tokenInput = findViewById<EditText>(R.id.etToken)
        fun busy(active: Boolean) {
            connect.isEnabled = !active
            serverInput.isEnabled = !active
            tokenInput.isEnabled = !active
            val visibility = if (active) View.GONE else View.VISIBLE
            serverInput.visibility = visibility
            tokenInput.visibility = visibility
            connect.visibility = visibility
            status.textSize = if (active) 40f else 16f
        }
        busy(true)
        status.text = "Connexion…"
        status.setTextColor(getColor(R.color.accent))
        val client = httpClient.newBuilder().followRedirects(false)
            .followSslRedirects(false).retryOnConnectionFailure(false)
            .callTimeout(12, java.util.concurrent.TimeUnit.SECONDS).build()
        fun post(path: String, body: JSONObject): JSONObject {
            val request = Request.Builder().url("$origin/api/v1/pairing/$path")
                .post(body.toString().toRequestBody("application/json".toMediaType())).build()
            return client.newCall(request).execute().use { response ->
                if (!response.isSuccessful) throw PairError(response.code)
                JSONObject(response.body?.string().orEmpty())
            }
        }
        scope.launch {
            val problem = try {
                val start = post("start", JSONObject().put("platform", "android"))
                val digits = start.getString("code")
                require(digits.matches(Regex("[0-9]{6}")))
                val proof = JSONObject().put("device_secret", start.getString("device_secret"))
                    .put("delivery_id", java.util.UUID.randomUUID().toString().replace("-", ""))
                val deadline = SystemClock.elapsedRealtime() + start.getLong("expires_in") * 1000L
                while (isActive && SystemClock.elapsedRealtime() < deadline + 45000L) {
                    val seconds = ((deadline - SystemClock.elapsedRealtime()) / 1000).coerceAtLeast(0)
                    withContext(Dispatchers.Main) {
                        status.text = if (seconds == 0L) "Vérification…" else "${digits.take(3)} ${digits.drop(3)}\n" +
                            "%d min %02d s".format(seconds / 60, seconds % 60)
                    }
                    delay(3000)
                    val result = try { post("poll", proof) } catch (_: java.io.IOException) { continue }
                    if (result.optString("status") != "paired") continue
                    val token = result.getString("player_token")
                    require(token.startsWith("eyJ"))
                    config.backendUrl = origin
                    config.playerToken = token
                    withContext(Dispatchers.Main) {
                        startActivity(Intent(this@SetupActivity, MainActivity::class.java)
                            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TASK))
                        finish()
                    }
                    return@launch
                }
                "Code expiré. Demandez un nouveau code."
            } catch (e: CancellationException) {
                throw e
            } catch (e: PairError) {
                when (e.status) {
                    410 -> "Code expiré ou utilisé. Vérifiez la console avant de réessayer."
                    429 -> "Trop de tentatives. Patientez une minute."
                    else -> "Association indisponible sur ce serveur (HTTP ${e.status})."
                }
            } catch (_: Exception) {
                "Serveur indisponible. Vérifiez son adresse et le réseau."
            }
            withContext(Dispatchers.Main) {
                busy(false)
                status.setTextColor(getColor(R.color.error))
                status.text = problem
                connect.requestFocus()
            }
        }
    }

    private class PairError(val status: Int) : Exception()

    override fun onDestroy() {
        scope.cancel()
        super.onDestroy()
    }

    private fun registerPlayer(
        serverUrl: String,
        orgToken: String,
        config: PlayerConfig,
        tvStatus: TextView,
        btnConnect: Button,
    ) {
        scope.launch {
            try {
                val body = JSONObject().apply {
                    put("player_name", "Android Player")
                    put("player_os", "android-${Build.SUPPORTED_ABIS.firstOrNull() ?: "arm64"}")
                    put("player_version", BuildConfig.VERSION_NAME)
                    put("org_token", orgToken)
                }.toString()

                val request = Request.Builder()
                    .url("$serverUrl/api/v1/players/register")
                    .post(body.toRequestBody("application/json".toMediaType()))
                    .build()

                httpClient.newCall(request).execute().use { response ->
                    val responseBody = response.body?.string() ?: ""
                    if (!response.isSuccessful) {
                        val detail = try {
                            JSONObject(responseBody).optString("detail", "HTTP ${response.code}")
                        } catch (e: Exception) {
                            "HTTP ${response.code}"
                        }
                        withContext(Dispatchers.Main) {
                            tvStatus.setTextColor(getColor(R.color.error))
                            tvStatus.text = "Registration failed: $detail"
                            btnConnect.isEnabled = true
                        }
                        return@use
                    }

                    val json = JSONObject(responseBody)
                    val playerToken = json.getString("player_token")

                    config.backendUrl = serverUrl
                    config.playerToken = playerToken

                    withContext(Dispatchers.Main) {
                        tvStatus.setTextColor(getColor(R.color.accent))
                        tvStatus.text = "Connected! Starting player..."
                        startActivity(
                            Intent(this@SetupActivity, MainActivity::class.java)
                                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TASK)
                        )
                        finish()
                    }
                }
            } catch (e: Exception) {
                withContext(Dispatchers.Main) {
                    tvStatus.setTextColor(getColor(R.color.error))
                    tvStatus.text = "Error: ${e.message}"
                    btnConnect.isEnabled = true
                }
            }
        }
    }
}
