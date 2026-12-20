package com.riftremote.app

import android.Manifest
import android.annotation.SuppressLint
import android.app.Activity
import android.app.AlertDialog
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.ColorDrawable
import android.graphics.drawable.GradientDrawable
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import android.provider.Settings
import android.text.InputType
import android.util.TypedValue
import android.view.Gravity
import android.view.Menu
import android.view.MenuItem
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.webkit.CookieManager
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.EditText
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import com.google.mlkit.vision.barcode.common.Barcode
import com.google.mlkit.vision.codescanner.GmsBarcodeScannerOptions
import com.google.mlkit.vision.codescanner.GmsBarcodeScanning
import kotlin.concurrent.thread

class MainActivity : Activity() {
    private companion object {
        val BG = Color.parseColor("#0B1220")
        val CARD = Color.parseColor("#1C2744")
        val GOLD = Color.parseColor("#C8AA6E")
        val TXT = Color.parseColor("#E8EEFC")
        val MUT = Color.parseColor("#8D9BBD")
        const val M_RELOAD = 1
        const val M_PAIR = 2
        const val M_NOTIFY = 3
        const val M_BATTERY = 4
    }

    private lateinit var prefs: Prefs
    private var web: WebView? = null
    private val main = Handler(Looper.getMainLooper())

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        prefs = Prefs(this)
        actionBar?.setBackgroundDrawable(ColorDrawable(BG))
        RemoteService.channels(this)
        if (handlePairIntent(intent)) return
        if (prefs.paired) {
            // Confere o PC (sem enviar o token) antes de abrir a página: o IP salvo pode ser de outro aparelho agora.
            reconnect()
            startNotifications()
        } else {
            showPairing(null)
        }
    }

    // singleTask: com o app já aberto, o QR lido pela câmera chega aqui.
    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        handlePairIntent(intent)
    }

    /**
     * QR de pareamento lido pela câmera (riftremote://pair?u=...): pareia na hora.
     * Se o app já estiver pareado com OUTRO PC, pergunta antes (um link qualquer não troca o PC escondido).
     */
    private fun handlePairIntent(i: Intent?): Boolean {
        val data = i?.data ?: return false
        if (data.scheme?.lowercase() != PairLink.APP_SCHEME) return false
        setIntent(Intent(i).setData(null))  // não pareia de novo se a tela for recriada
        val raw = data.toString()
        val link = PairLink.parse(raw)
        if (link == null) {
            showPairing("Esse código não é um link do Rift Remote.")
            return true
        }
        if (prefs.paired && link.token != prefs.token) {
            if (web == null) showPairing(null)  // aberto pelo link: tela de fundo enquanto o diálogo pergunta
            AlertDialog.Builder(this)
                .setTitle("Parear com outro PC?")
                .setMessage("Este celular está pareado com outro PC. Trocar para o PC em ${link.host}:${link.port}?")
                .setPositiveButton("Trocar") { _, _ -> pair(raw) }
                .setNegativeButton("Cancelar") { _, _ -> reconnect() }
                .setCancelable(false)
                .show()
        } else {
            pair(raw)
        }
        return true
    }

    override fun onResume() {
        super.onResume()
        if (prefs.paired && prefs.notify) RemoteService.start(this)
    }

    override fun onDestroy() {
        web?.destroy()
        web = null
        super.onDestroy()
    }

    // ---------------------------------------------------------------- telas nativas
    private fun dp(v: Int) = TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_DIP, v.toFloat(), resources.displayMetrics).toInt()

    private fun button(label: String, primary: Boolean, onClick: () -> Unit) = Button(this).apply {
        text = label
        isAllCaps = false
        textSize = 17f
        setTypeface(typeface, Typeface.BOLD)
        setTextColor(if (primary) Color.parseColor("#1A1405") else TXT)
        background = GradientDrawable().apply { cornerRadius = dp(14).toFloat(); setColor(if (primary) GOLD else CARD) }
        minHeight = dp(56)
        stateListAnimator = null
        setOnClickListener { onClick() }
        layoutParams = LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT).apply { topMargin = dp(12) }
    }

    private fun screen(title: String, body: String, vararg buttons: Pair<String, () -> Unit>) {
        web?.destroy()
        web = null
        val box = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(24), dp(36), dp(24), dp(24))
            gravity = Gravity.CENTER_HORIZONTAL
        }
        box.addView(ImageView(this).apply {
            setImageResource(R.mipmap.ic_launcher)
            layoutParams = LinearLayout.LayoutParams(dp(88), dp(88)).apply { bottomMargin = dp(20) }
        })
        box.addView(TextView(this).apply {
            text = title
            textSize = 24f
            setTextColor(GOLD)
            setTypeface(typeface, Typeface.BOLD)
            gravity = Gravity.CENTER
        })
        box.addView(TextView(this).apply {
            text = body
            textSize = 16f
            setTextColor(MUT)
            setLineSpacing(0f, 1.25f)
            layoutParams = LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT).apply { topMargin = dp(14); bottomMargin = dp(12) }
        })
        buttons.forEachIndexed { i, (label, action) -> box.addView(button(label, i == 0, action)) }
        setContentView(ScrollView(this).apply { setBackgroundColor(BG); addView(box) })
        invalidateOptionsMenu()
    }

    private fun showPairing(problem: String?) {
        val steps = "1. No PC, abra o Rift Remote e clique em Conectar celular.\n" +
            "2. Toque em Ler QR code e aponte para a tela do PC.\n\n" +
            "O celular precisa estar no mesmo Wi-Fi do PC (ou no Tailscale)."
        screen(
            "Parear com o PC",
            if (problem != null) "$problem\n\n$steps" else steps,
            "Ler QR code" to ::scan,
            "Colar link" to ::pasteLink,
        )
    }

    private fun showOffline() {
        screen(
            "Não achei o PC",
            "Confira se o Rift Remote está aberto no PC e se o celular está no mesmo Wi-Fi.\n\nÚltimo endereço: ${prefs.host}:${prefs.port}",
            "Tentar de novo" to ::reconnect,
            "Parear de novo" to { showPairing(null) },
        )
    }

    // ---------------------------------------------------------------- pareamento
    private fun scan() {
        val opts = GmsBarcodeScannerOptions.Builder().setBarcodeFormats(Barcode.FORMAT_QR_CODE).build()
        GmsBarcodeScanning.getClient(this, opts).startScan()
            .addOnSuccessListener { pair(it.rawValue ?: "") }
            .addOnFailureListener { toast("Não consegui abrir o leitor de QR code. Use Colar link.") }
    }

    private fun pasteLink() {
        val input = EditText(this).apply {
            hint = "http://192.168.0.10:8787/?t=..."
            inputType = InputType.TYPE_TEXT_VARIATION_URI
            setSingleLine()
        }
        AlertDialog.Builder(this)
            .setTitle("Link do PC")
            .setMessage("Cole o link que aparece no Rift Remote do PC.")
            .setView(input)
            .setPositiveButton("Conectar") { _, _ -> pair(input.text.toString()) }
            .setNegativeButton("Cancelar", null)
            .show()
    }

    private fun pair(raw: String) {
        val link = PairLink.parse(raw) ?: return showPairing("Esse código não é um link do Rift Remote.")
        screen("Conectando…", "${link.host}:${link.port}")
        thread {
            val id = Api.verify(link.baseUrl, link.token)
            main.post {
                if (id == null) {
                    showPairing("Não consegui falar com o PC em ${link.host}:${link.port}. O Rift Remote está aberto no PC?")
                } else {
                    prefs.save(link, id)
                    prefs.notify = true
                    CookieManager.getInstance().removeAllCookies(null)
                    toast("Pareado!")
                    openRemote()
                    startNotifications()
                }
            }
        }
    }

    private fun reconnect() {
        screen("Procurando o PC…", "Tentando ${prefs.host}:${prefs.port} e procurando no Wi-Fi.")
        thread {
            val ok = Api.verify(prefs.baseUrl, prefs.token) == prefs.pcId || Discovery.relocate(prefs)
            main.post { if (ok) openRemote() else showOffline() }
        }
    }

    // ---------------------------------------------------------------- telas do jogo (servidas pelo PC)
    @SuppressLint("SetJavaScriptEnabled")
    private fun openRemote() {
        web?.destroy()
        val w = WebView(this)
        w.setBackgroundColor(BG)
        w.settings.apply {
            javaScriptEnabled = true
            domStorageEnabled = true
            mediaPlaybackRequiresUserGesture = false
            userAgentString = "$userAgentString RiftRemoteApp/${BuildConfig.VERSION_NAME}"
        }
        CookieManager.getInstance().setAcceptCookie(true)
        w.webChromeClient = WebChromeClient()
        w.webViewClient = object : WebViewClient() {
            override fun onReceivedError(view: WebView, request: WebResourceRequest, error: WebResourceError) {
                if (request.isForMainFrame) reconnectOrOffline()
            }

            override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
                val u = request.url
                if (u.host == prefs.host) return false
                runCatching { startActivity(Intent(Intent.ACTION_VIEW, u)) }
                return true
            }
        }
        setContentView(w)
        web = w
        w.loadUrl(prefs.baseUrl + "/?t=" + Uri.encode(prefs.token))
        invalidateOptionsMenu()
    }

    private fun reconnectOrOffline() {
        // Primeiro tenta achar o PC no Wi-Fi (o IP pode ter mudado); se não achar, mostra a tela de ajuda.
        thread {
            val moved = Discovery.relocate(prefs)
            main.post { if (moved) openRemote() else showOffline() }
        }
    }

    // ---------------------------------------------------------------- notificações
    private fun startNotifications() {
        if (Build.VERSION.SDK_INT >= 33 &&
            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) {
            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), 1)
        }
        if (prefs.notify) RemoteService.start(this)
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (grantResults.firstOrNull() == PackageManager.PERMISSION_GRANTED) {
            RemoteService.start(this)
            maybeAskBattery()
        } else if (requestCode == 1) {
            toast("Sem permissão, o celular não avisa com a tela bloqueada.")
        }
    }

    private fun batteryRestricted(): Boolean =
        !getSystemService(PowerManager::class.java).isIgnoringBatteryOptimizations(packageName)

    private fun maybeAskBattery() {
        if (!batteryRestricted()) return
        AlertDialog.Builder(this)
            .setTitle("Avisos com a tela bloqueada")
            .setMessage("Para o Android não fechar o Rift Remote em segundo plano, permita que ele rode sem restrição de bateria.")
            .setPositiveButton("Permitir") { _, _ -> openBatterySettings() }
            .setNegativeButton("Agora não", null)
            .show()
    }

    @SuppressLint("BatteryLife")
    private fun openBatterySettings() {
        val direct = Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, Uri.parse("package:$packageName"))
        runCatching { startActivity(direct) }.onFailure {
            runCatching { startActivity(Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS)) }
        }
    }

    // ---------------------------------------------------------------- menu
    override fun onCreateOptionsMenu(menu: Menu): Boolean {
        if (!prefs.paired) return false
        menu.add(0, M_RELOAD, 0, "Recarregar")
        menu.add(0, M_PAIR, 1, "Parear com outro PC")
        menu.add(0, M_NOTIFY, 2, "Avisos com a tela bloqueada").apply { isCheckable = true; isChecked = prefs.notify }
        if (batteryRestricted()) menu.add(0, M_BATTERY, 3, "Não deixar o Android fechar o app")
        return true
    }

    override fun onOptionsItemSelected(item: MenuItem): Boolean {
        when (item.itemId) {
            M_RELOAD -> if (web != null) web?.reload() else reconnect()
            M_PAIR -> showPairing(null)
            M_NOTIFY -> {
                prefs.notify = !prefs.notify
                if (prefs.notify) startNotifications() else RemoteService.stop(this)
                toast(if (prefs.notify) "Avisos ligados" else "Avisos desligados")
                invalidateOptionsMenu()
            }
            M_BATTERY -> openBatterySettings()
            else -> return super.onOptionsItemSelected(item)
        }
        return true
    }

    @Deprecated("Deprecated in Java")
    override fun onBackPressed() {
        val w = web
        if (w != null && w.canGoBack()) w.goBack() else {
            @Suppress("DEPRECATION")
            super.onBackPressed()
        }
    }

    private fun toast(msg: String) = Toast.makeText(this, msg, Toast.LENGTH_LONG).show()
}
