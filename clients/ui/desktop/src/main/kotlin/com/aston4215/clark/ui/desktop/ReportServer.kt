package com.aston4215.clark.ui.desktop

import com.sun.net.httpserver.HttpExchange
import com.sun.net.httpserver.HttpServer
import java.io.File
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.URI
import java.nio.file.Files
import java.security.SecureRandom
import java.util.HexFormat
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.Executors
import kotlin.concurrent.thread

/**
 * HTML files of this computer over http, for this app's tabs: a page opened as a file names no Referer, and map servers
 * (OpenStreetMap) then answer with a refusal in place of the map. On 127.0.0.1, below a random path for each folder. As
 * from a file, a page shows what lies beside it, but its scripts get no text of it: a fetch, a frame or a worker is
 * refused by what the browser says the request is for. (A sandboxed origin would do that too, but names no Referer
 * either.) A PDF shows in the browser's own viewer: opened itself, or in a page's embed, object or iframe (its text
 * stays out of the page's scripts too).
 */
internal object ReportServer {
    private val folders = ConcurrentHashMap<String, File>() // the random path -> its folder
    private val HTML = setOf("html", "htm")
    private val SHOWN = setOf("image", "style", "script", "font", "audio", "video", "track") // Sec-Fetch-Dest
    private val PDF_SHOWN = setOf("document", "embed", "object", "iframe")
    private val TYPES =
        mapOf(
            "html" to "text/html",
            "htm" to "text/html",
            "css" to "text/css",
            "js" to "text/javascript",
            "mjs" to "text/javascript",
            "json" to "application/json",
            "svg" to "image/svg+xml",
            "pdf" to "application/pdf",
        ) // the registry may say otherwise

    private val server by lazy {
        HttpServer.create(InetSocketAddress(InetAddress.getLoopbackAddress(), 0), 0).apply {
            executor =
                Executors.newFixedThreadPool(4) {
                    thread(start = false, name = "clark-reports", isDaemon = true) { it.run() }
                }
            createContext("/") { x -> x.use { runCatching { answer(it) } } }
            start()
        }
    }
    private val base by lazy { "http://127.0.0.1:${server.address.port}" }

    /**
     * Where a tab opens [address]: an HTML or PDF file through here, anything else as it is. So is a page that names
     * other files by file: itself, which only a page opened as a file may show.
     */
    fun open(address: String): String {
        val file = file(address)?.takeIf { it.isFile && it.extension.lowercase() in HTML + "pdf" } ?: return address
        if (
            file.extension.lowercase() in HTML &&
                runCatching { Regex("[\"'(=]file:", RegexOption.IGNORE_CASE).containsMatchIn(file.readText()) }
                    .getOrDefault(true)
        )
            return address
        val folder = file.canonicalFile.parentFile
        val key =
            folders.entries.firstOrNull { it.value == folder }?.key
                ?: HexFormat.of().formatHex(ByteArray(16).also { SecureRandom().nextBytes(it) }).also {
                    folders[it] = folder
                }
        return URI("http", null, "127.0.0.1", server.address.port, "/$key/${file.name}", null, null).toASCIIString()
    }

    /** The file address [location] stands for; itself when it is not from here. */
    fun shown(location: String): String {
        if (folders.isEmpty() || !location.startsWith("$base/")) return location
        val (_, key, rest) = URI(location).path.split('/', limit = 3).takeIf { it.size == 3 } ?: return location
        return fileUrl(File(folders[key] ?: return location, rest))
    }

    fun fileUrl(file: File): String = file.toURI().toASCIIString().replaceFirst(Regex("^file:/(?!/)"), "file:///")

    private fun file(address: String): File? =
        if (!address.startsWith("file:///")) null
        else runCatching { File(URI(address.substringBefore('#').substringBefore('?'))) }.getOrNull()

    private fun answer(x: HttpExchange) {
        val (_, key, rest) =
            x.requestURI.path.split('/', limit = 3).takeIf { it.size == 3 } ?: return x.sendResponseHeaders(404, -1)
        val folder = folders[key]?.toPath()
        val at = folder?.let { runCatching { it.resolve(rest).toRealPath() }.getOrNull() }
        val use = x.requestHeaders.getFirst("Sec-Fetch-Dest")
        val ext = at?.toFile()?.extension?.lowercase()
        if (use !in SHOWN && !(use == "document" && ext in HTML) && !(use in PDF_SHOWN && ext == "pdf"))
            return x.sendResponseHeaders(403, -1)
        if (
            x.requestMethod != "GET" ||
                x.requestHeaders.getFirst("Host") != base.removePrefix("http://") ||
                at == null ||
                !at.startsWith(folder.toRealPath()) ||
                !Files.isRegularFile(at)
        )
            return x.sendResponseHeaders(404, -1)
        val type = TYPES[at.toFile().extension.lowercase()] ?: runCatching { Files.probeContentType(at) }.getOrNull()
        x.responseHeaders.add("Content-Type", type ?: "application/octet-stream")
        x.responseHeaders.add(
            "Cross-Origin-Opener-Policy",
            "noopener-allow-popups",
        ) // a page it opens is out of its reach
        x.responseHeaders.add("Cache-Control", "no-store") // shown again, it is what the file holds now
        val size = Files.size(at)
        x.sendResponseHeaders(200, if (size == 0L) -1 else size)
        Files.copy(at, x.responseBody)
    }
}
