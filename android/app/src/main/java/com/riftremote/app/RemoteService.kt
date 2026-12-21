package com.riftremote.app

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.media.AudioAttributes
import android.media.RingtoneManager
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import org.json.JSONObject
import java.util.concurrent.TimeUnit
import kotlin.concurrent.thread

/**
 * Mantém um WebSocket com o PC enquanto o app está em segundo plano ou com a tela bloqueada,
 * e mostra notificações quando a partida é encontrada e quando é a sua vez na seleção.
 * Tudo direto com o PC na rede local: sem nuvem, sem Firebase.
 */
class RemoteService : Service() {
    companion object {
        const val CH_STATUS = "status"
        const val CH_ALERT = "alerts"
        const val ID_STATUS = 1
        const val ID_READY = 2
        const val ID_TURN = 3
        const val ID_SWAP = 4
        const val ID_INVITE = 5

        fun start(ctx: Context) {
            val i = Intent(ctx, RemoteService::class.java)
            try {
                if (Build.VERSION.SDK_INT >= 26) ctx.startForegroundService(i) else ctx.startService(i)
            } catch (e: Exception) {
                // Android pode recusar iniciar em segundo plano; o app tenta de novo ao abrir.
            }
        }

        fun stop(ctx: Context) {
            ctx.stopService(Intent(ctx, RemoteService::class.java))
        }

        fun channels(ctx: Context) {
            val nm = ctx.getSystemService(NotificationManager::class.java)
            nm.createNotificationChannel(
                NotificationChannel(CH_STATUS, "Conexão com o PC", NotificationManager.IMPORTANCE_MIN).apply {
                    description = "Aviso fixo enquanto o Rift Remote está ligado ao PC"
                    setShowBadge(false)
                })
            nm.createNotificationChannel(
                NotificationChannel(CH_ALERT, "Partida e sua vez", NotificationManager.IMPORTANCE_HIGH).apply {
                    description = "Partida encontrada e hora de banir ou escolher"
                    enableVibration(true)
                    vibrationPattern = longArrayOf(0, 250, 120, 250, 120, 400)
                    lockscreenVisibility = Notification.VISIBILITY_PUBLIC
                    setSound(
                        RingtoneManager.getDefaultUri(RingtoneManager.TYPE_NOTIFICATION),
                        AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_NOTIFICATION_EVENT).build()
                    )
                })
        }

        fun openAppIntent(ctx: Context): PendingIntent = PendingIntent.getActivity(
            ctx, 0, Intent(ctx, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
        )

        fun actionIntent(ctx: Context, action: String, code: Int): PendingIntent = PendingIntent.getBroadcast(
            ctx, code, Intent(ctx, ActionReceiver::class.java).setAction(action),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
        )

        private val PHASES = mapOf(
            "None" to "no menu", "Lobby" to "no lobby", "Matchmaking" to "na fila",
            "ReadyCheck" to "partida encontrada", "ChampSelect" to "seleção de campeões",
            "GameStart" to "em partida", "InProgress" to "em partida", "Reconnect" to "em partida",
            "WaitingForStats" to "fim de jogo", "PreEndOfGame" to "fim de jogo", "EndOfGame" to "fim de jogo"
        )
    }

    private lateinit var prefs: Prefs
    private lateinit var nm: NotificationManager
    private val main = Handler(Looper.getMainLooper())
    private val client = OkHttpClient.Builder()
        .pingInterval(20, TimeUnit.SECONDS)
        .connectTimeout(5, TimeUnit.SECONDS)
        .readTimeout(0, TimeUnit.MILLISECONDS)
        .build()
    private var ws: WebSocket? = null
    private var failures = 0
    private var stopped = false
    private var readyKey: String? = null
    private var turnKey: String? = null
    private var swapKey: String? = null
    private var inviteKey: String? = null
    private var lastStatus = ""

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        prefs = Prefs(this)
        nm = getSystemService(NotificationManager::class.java)
        channels(this)
        val n = statusNotification("Conectando ao PC…")
        if (Build.VERSION.SDK_INT >= 34) {
            startForeground(ID_STATUS, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE)
        } else {
            startForeground(ID_STATUS, n)
        }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (!prefs.paired || !prefs.notify) {
            stopSelf()
            return START_NOT_STICKY
        }
        if (ws == null) connect()
        return START_STICKY
    }

    override fun onDestroy() {
        stopped = true
        main.removeCallbacksAndMessages(null)
        ws?.close(1000, null)
        ws = null
        nm.cancel(ID_READY)
        nm.cancel(ID_TURN)
        nm.cancel(ID_SWAP)
        nm.cancel(ID_INVITE)
        client.dispatcher.executorService.shutdown()
        super.onDestroy()
    }

    private var verifying = false

    private fun connect() {
        if (stopped || ws != null || verifying) return
        // O token vai no cookie do WebSocket: antes, confere (sem enviá-lo) que o endereço salvo
        // ainda é o PC pareado, e não outro aparelho que ficou com o mesmo IP.
        verifying = true
        val base = prefs.baseUrl
        thread {
            val ok = Api.verify(base, prefs.token) == prefs.pcId
            main.post {
                verifying = false
                if (stopped || ws != null) return@post
                if (ok) open() else retry()
            }
        }
    }

    private fun open() {
        val req = Request.Builder().url(prefs.wsUrl).header("Cookie", "lc=" + prefs.token).build()
        ws = client.newWebSocket(req, object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                main.post { failures = 0 }
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                main.post { runCatching { onState(JSONObject(text)) } }
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                main.post { lost(webSocket) }
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                main.post { lost(webSocket) }
            }
        })
    }

    private fun lost(socket: WebSocket) {
        if (stopped || socket != ws) return
        ws = null
        retry()
    }

    private fun retry() {
        if (stopped) return
        failures++
        updateStatus("Procurando o PC…")
        clearAlerts()
        val delay = minOf(30_000L, 2_000L * failures)
        if (failures % 3 == 0) {
            // Talvez o IP do PC tenha mudado: procura na rede antes de tentar de novo.
            thread { Discovery.relocate(prefs); main.postDelayed({ connect() }, 500) }
        } else {
            main.postDelayed({ connect() }, delay)
        }
    }

    private fun onState(j: JSONObject) {
        val connected = j.optBoolean("connected")
        val phase = j.optString("phase")
        updateStatus(if (!connected) "PC conectado · LoL fechado" else "PC conectado · " + (PHASES[phase] ?: phase))

        val rc = j.optJSONObject("readyCheck")
        if (connected && phase == "ReadyCheck" && rc != null && rc.optString("response") == "None") {
            if (readyKey == null) {
                readyKey = "ready"
                notifyReady()
            }
        } else if (readyKey != null) {
            readyKey = null
            nm.cancel(ID_READY)
        }

        val mine = j.optJSONObject("champSelect")?.optJSONObject("mine")
        if (connected && phase == "ChampSelect" && mine != null) {
            val key = "turn" + mine.optInt("id")
            if (key != turnKey) {
                turnKey = key
                notifyTurn(mine.optString("type") == "ban")
            }
        } else if (turnKey != null) {
            turnKey = null
            nm.cancel(ID_TURN)
        }

        // Pedido de troca de um aliado (campeão no ARAM/Desordem, ordem de escolha ou rota).
        val swaps = j.optJSONObject("champSelect")?.optJSONArray("swaps")
        var incoming: JSONObject? = null
        if (connected && phase == "ChampSelect" && swaps != null) {
            for (i in 0 until swaps.length()) {
                val s = swaps.optJSONObject(i) ?: continue
                if (s.optString("state") == "RECEIVED") { incoming = s; break }
            }
        }
        if (incoming != null) {
            val key = incoming.optString("kind") + incoming.optInt("id")
            if (key != swapKey) {
                swapKey = key
                notifySwap(incoming.optString("kind"))
            }
        } else if (swapKey != null) {
            swapKey = null
            nm.cancel(ID_SWAP)
        }

        // Convite de um amigo para o grupo: toque abre o app para aceitar ou recusar.
        val invites = j.optJSONArray("invites")
        val inv = if (connected && invites != null && invites.length() > 0) invites.optJSONObject(0) else null
        if (inv != null) {
            val key = inv.optString("id")
            if (key != inviteKey) {
                inviteKey = key
                notifyInvite(inv.optString("from"), inv.optString("queue"))
            }
        } else if (inviteKey != null) {
            inviteKey = null
            nm.cancel(ID_INVITE)
        }
    }

    private fun clearAlerts() {
        readyKey = null
        turnKey = null
        swapKey = null
        inviteKey = null
        nm.cancel(ID_READY)
        nm.cancel(ID_TURN)
        nm.cancel(ID_SWAP)
        nm.cancel(ID_INVITE)
    }

    private fun statusNotification(text: String): Notification =
        Notification.Builder(this, CH_STATUS)
            .setSmallIcon(R.drawable.ic_stat)
            .setContentTitle("Rift Remote")
            .setContentText(text)
            .setOngoing(true)
            .setShowWhen(false)
            .setContentIntent(openAppIntent(this))
            .addAction(Notification.Action.Builder(null, "Desligar avisos",
                actionIntent(this, ActionReceiver.STOP, 10)).build())
            .build()

    private fun updateStatus(text: String) {
        if (text == lastStatus) return
        lastStatus = text
        nm.notify(ID_STATUS, statusNotification(text))
    }

    private fun notifyReady() {
        val n = Notification.Builder(this, CH_ALERT)
            .setSmallIcon(R.drawable.ic_stat)
            .setContentTitle("Partida encontrada!")
            .setContentText("Aceite antes que o tempo acabe.")
            .setCategory(Notification.CATEGORY_EVENT)
            .setVisibility(Notification.VISIBILITY_PUBLIC)
            .setAutoCancel(true)
            .setTimeoutAfter(20_000)
            .setContentIntent(openAppIntent(this))
            .addAction(Notification.Action.Builder(null, "Aceitar", actionIntent(this, ActionReceiver.ACCEPT, 11)).build())
            .addAction(Notification.Action.Builder(null, "Recusar", actionIntent(this, ActionReceiver.DECLINE, 12)).build())
            .build()
        nm.notify(ID_READY, n)
    }

    private fun notifyTurn(ban: Boolean) {
        val n = Notification.Builder(this, CH_ALERT)
            .setSmallIcon(R.drawable.ic_stat)
            .setContentTitle(if (ban) "Sua vez de banir!" else "Sua vez de escolher!")
            .setContentText("Toque para abrir a seleção de campeões.")
            .setCategory(Notification.CATEGORY_EVENT)
            .setVisibility(Notification.VISIBILITY_PUBLIC)
            .setAutoCancel(true)
            .setContentIntent(openAppIntent(this))
            .build()
        nm.notify(ID_TURN, n)
    }

    private fun notifyInvite(from: String, queue: String) {
        val who = from.ifBlank { "Um amigo" }
        val n = Notification.Builder(this, CH_ALERT)
            .setSmallIcon(R.drawable.ic_stat)
            .setContentTitle("Convite para jogar")
            .setContentText("$who te convidou" + (if (queue.isNotBlank()) " · $queue" else "") + ". Toque para responder.")
            .setCategory(Notification.CATEGORY_SOCIAL)
            .setVisibility(Notification.VISIBILITY_PRIVATE)
            .setPublicVersion(Notification.Builder(this, CH_ALERT).setSmallIcon(R.drawable.ic_stat)
                .setContentTitle("Convite para jogar").build())
            .setAutoCancel(true)
            .setContentIntent(openAppIntent(this))
            .build()
        nm.notify(ID_INVITE, n)
    }

    private fun notifySwap(kind: String) {
        val what = when (kind) {
            "pickOrder" -> "trocar a ordem de escolha"
            "position" -> "trocar de rota"
            else -> "trocar de campeão"
        }
        val n = Notification.Builder(this, CH_ALERT)
            .setSmallIcon(R.drawable.ic_stat)
            .setContentTitle("Pedido de troca")
            .setContentText("Um aliado quer $what. Toque para responder.")
            .setCategory(Notification.CATEGORY_EVENT)
            .setVisibility(Notification.VISIBILITY_PUBLIC)
            .setAutoCancel(true)
            .setContentIntent(openAppIntent(this))
            .build()
        nm.notify(ID_SWAP, n)
    }
}

/** Botões das notificações: Aceitar / Recusar a partida e Desligar avisos. */
class ActionReceiver : BroadcastReceiver() {
    companion object {
        const val ACCEPT = "com.riftremote.app.ACCEPT"
        const val DECLINE = "com.riftremote.app.DECLINE"
        const val STOP = "com.riftremote.app.STOP"
    }

    override fun onReceive(ctx: Context, intent: Intent) {
        val prefs = Prefs(ctx)
        val nm = ctx.getSystemService(NotificationManager::class.java)
        when (intent.action) {
            STOP -> {
                prefs.notify = false
                RemoteService.stop(ctx)
            }
            ACCEPT, DECLINE -> {
                val accept = intent.action == ACCEPT
                val pending = goAsync()
                thread {
                    try {
                        val ok = Api.post(prefs.baseUrl, prefs.token, if (accept) "/api/accept" else "/api/decline")
                        if (ok) {
                            nm.cancel(RemoteService.ID_READY)
                        } else {
                            nm.notify(RemoteService.ID_READY, Notification.Builder(ctx, RemoteService.CH_ALERT)
                                .setSmallIcon(R.drawable.ic_stat)
                                .setContentTitle(if (accept) "Não consegui aceitar" else "Não consegui recusar")
                                .setContentText("Abra o Rift Remote e tente de novo.")
                                .setAutoCancel(true)
                                .setContentIntent(RemoteService.openAppIntent(ctx))
                                .build())
                        }
                    } finally {
                        pending.finish()
                    }
                }
            }
        }
    }
}
