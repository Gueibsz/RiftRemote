package com.riftremote.app

import android.content.Context
import android.net.Uri
import org.json.JSONObject
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.HttpURLConnection
import java.net.InetAddress
import java.net.SocketTimeoutException
import java.net.URL
import java.security.MessageDigest
import java.security.SecureRandom
import javax.crypto.Mac
import javax.crypto.spec.SecretKeySpec

/** Dados do PC pareado, guardados só neste celular (armazenamento privado do app). */
class Prefs(ctx: Context) {
    private val sp = ctx.getSharedPreferences("rift", Context.MODE_PRIVATE)

    val scheme: String get() = sp.getString("scheme", "http") ?: "http"
    val host: String get() = sp.getString("host", "") ?: ""
    val port: Int get() = sp.getInt("port", 8787)
    val token: String get() = sp.getString("token", "") ?: ""
    val pcId: String get() = sp.getString("pcId", "") ?: ""
    val paired: Boolean get() = host.isNotEmpty() && token.isNotEmpty()
    var notify: Boolean
        get() = sp.getBoolean("notify", true)
        set(v) = sp.edit().putBoolean("notify", v).apply()

    val baseUrl: String get() = "$scheme://$host:$port"
    val wsUrl: String get() = (if (scheme == "https") "wss" else "ws") + "://$host:$port/ws"

    fun save(link: PairLink, id: String) {
        sp.edit().putString("scheme", link.scheme).putString("host", link.host).putInt("port", link.port)
            .putString("token", link.token).putString("pcId", id).apply()
    }

    fun updateAddress(host: String, port: Int) {
        sp.edit().putString("host", host).putInt("port", port).apply()
    }

    fun clear() {
        sp.edit().remove("host").remove("token").remove("pcId").apply()
    }
}

/**
 * Link do QR code do PC: http://IP:PORTA/?t=TOKEN, ou riftremote://pair?u=<esse link> (o QR de
 * pareamento do app: lido pela câmera do celular, abre o app direto).
 */
data class PairLink(val scheme: String, val host: String, val port: Int, val token: String) {
    val baseUrl: String get() = "$scheme://$host:$port"

    companion object {
        const val APP_SCHEME = "riftremote"

        fun parse(raw: String): PairLink? {
            val uri = runCatching { Uri.parse(raw.trim()) }.getOrNull() ?: return null
            if (uri.scheme?.lowercase() == APP_SCHEME) {
                if (uri.host != "pair") return null
                val inner = uri.getQueryParameter("u") ?: return null
                if (inner.trim().lowercase().startsWith("$APP_SCHEME:")) return null  // sem link dentro de link
                return parse(inner)
            }
            val scheme = uri.scheme?.lowercase() ?: return null
            if (scheme != "http" && scheme != "https") return null
            val host = uri.host?.takeIf { it.isNotEmpty() } ?: return null
            val token = uri.getQueryParameter("t")?.takeIf { it.length >= 16 } ?: return null
            val port = if (uri.port > 0) uri.port else if (scheme == "https") 443 else 80
            return PairLink(scheme, host, port, token)
        }
    }
}

object Api {
    private val random = SecureRandom()

    /**
     * Confere se o endereço é mesmo o PC pareado, SEM enviar o token: manda um desafio aleatório
     * e o PC responde com o HMAC dele usando o token. Devolve o id do PC, ou null se não respondeu
     * ou não provou que conhece o token (ex.: outro aparelho da rede se passando pelo PC).
     */
    fun verify(baseUrl: String, token: String): String? = try {
        val nonce = ByteArray(16).also { random.nextBytes(it) }.joinToString("") { "%02x".format(it) }
        val c = (URL("$baseUrl/api/hello?n=$nonce").openConnection() as HttpURLConnection).apply {
            connectTimeout = 4000
            readTimeout = 4000
            instanceFollowRedirects = false
        }
        try {
            if (c.responseCode == 200) {
                val j = JSONObject(c.inputStream.bufferedReader().use { it.readText() })
                val expected = proof(token, nonce)
                val got = j.optString("proof").toByteArray()
                if (j.optString("app") == "rift-remote" && MessageDigest.isEqual(got, expected.toByteArray()))
                    j.optString("id").ifEmpty { null }
                else null
            } else null
        } finally {
            c.disconnect()
        }
    } catch (e: Exception) {
        null
    }

    /** Mesmo cálculo do PC (pc_proof em rift_remote.py). */
    fun proof(token: String, nonce: String): String {
        val mac = Mac.getInstance("HmacSHA256")
        mac.init(SecretKeySpec(token.toByteArray(), "HmacSHA256"))
        return mac.doFinal("rift-remote-hello:$nonce".toByteArray()).joinToString("") { "%02x".format(it) }
    }

    /**
     * POST de um comando (ex.: /api/accept). Devolve true só se o PC respondeu 2xx E o cliente do LoL
     * aceitou: o PC responde 200 com {"ok": false} quando o cliente recusa o comando.
     */
    fun post(baseUrl: String, token: String, path: String): Boolean = try {
        val c = (URL(baseUrl + path).openConnection() as HttpURLConnection).apply {
            requestMethod = "POST"
            connectTimeout = 4000
            readTimeout = 6000
            doOutput = true
            setRequestProperty("X-Token", token)
            setRequestProperty("Content-Type", "application/json")
        }
        try {
            c.outputStream.use { it.write("{}".toByteArray()) }
            if (c.responseCode in 200..299) {
                val j = JSONObject(c.inputStream.bufferedReader().use { it.readText() })
                j.optBoolean("ok", false)
            } else false
        } finally {
            c.disconnect()
        }
    } catch (e: Exception) {
        false
    }
}

/** Acha o PC na rede local por broadcast UDP (o IP do PC pode mudar quando o roteador reinicia). */
object Discovery {
    data class Pc(val host: String, val port: Int, val id: String, val name: String)

    private const val PORT = 8788
    private val MAGIC = "RIFTREMOTE?".toByteArray()

    fun find(timeoutMs: Long = 1500): List<Pc> {
        val found = mutableListOf<Pc>()
        try {
            DatagramSocket().use { s ->
                s.broadcast = true
                s.soTimeout = 300
                s.send(DatagramPacket(MAGIC, MAGIC.size, InetAddress.getByName("255.255.255.255"), PORT))
                val end = System.currentTimeMillis() + timeoutMs
                val buf = ByteArray(2048)
                while (System.currentTimeMillis() < end) {
                    try {
                        val p = DatagramPacket(buf, buf.size)
                        s.receive(p)
                        val j = JSONObject(String(p.data, 0, p.length))
                        val ip = p.address?.hostAddress ?: continue
                        if (j.optString("app") == "rift-remote") {
                            found += Pc(ip, j.optInt("port", 8787), j.optString("id"), j.optString("name"))
                        }
                    } catch (e: SocketTimeoutException) {
                        // continua esperando até o prazo
                    } catch (e: org.json.JSONException) {
                        // resposta de outro programa: ignora
                    }
                }
            }
        } catch (e: Exception) {
            // sem Wi-Fi ou broadcast bloqueado
        }
        return found.distinctBy { it.id + "@" + it.host }
    }

    /** Procura o PC já pareado (mesmo id) e atualiza o endereço salvo. */
    fun relocate(prefs: Prefs): Boolean {
        val id = prefs.pcId.ifEmpty { return false }
        // Qualquer aparelho da rede pode responder com o id (ele é público): só aceita o endereço
        // que provar que conhece o token, sem que o token seja enviado a ele.
        for (pc in find().filter { it.id == id }) {
            if (Api.verify("${prefs.scheme}://${pc.host}:${pc.port}", prefs.token) == id) {
                prefs.updateAddress(pc.host, pc.port)
                return true
            }
        }
        return false
    }
}
