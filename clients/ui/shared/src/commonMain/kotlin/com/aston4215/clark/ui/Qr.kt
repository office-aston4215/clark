package com.aston4215.clark.ui

import androidx.compose.foundation.Canvas
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import kotlin.math.abs
import kotlin.math.floor

// A QR code of a short link (ISO/IEC 18004): byte mode, level L, versions 1 to 5, which hold their data in one block.
// ponytail: 106 bytes at most; longer text needs the interleaved blocks and version bits of versions 6 and up.

private val DATA = intArrayOf(19, 34, 55, 80, 108) // data codewords by version at level L
private val CHECK = intArrayOf(7, 10, 15, 20, 26) // error correction codewords

private fun times(a: Int, b: Int): Int { // in GF(256) of x^8 + x^4 + x^3 + x^2 + 1
    var r = 0
    for (i in 7 downTo 0) r = (r shl 1) xor ((r ushr 7) * 0x11D) xor (((b ushr i) and 1) * a)
    return r
}

/** The [n] Reed-Solomon check codewords of [data]. */
internal fun qrCheck(data: IntArray, n: Int): IntArray {
    val divisor = IntArray(n).also { it[n - 1] = 1 }
    var root = 1
    repeat(n) {
        for (j in 0 until n) divisor[j] = times(divisor[j], root) xor (if (j + 1 < n) divisor[j + 1] else 0)
        root = times(root, 2)
    }
    val rest = IntArray(n)
    for (b in data) {
        val factor = b xor rest[0]
        for (j in 0 until n) rest[j] = (if (j + 1 < n) rest[j + 1] else 0) xor times(divisor[j], factor)
    }
    return rest
}

/** The 15 format bits of level L with [mask]. */
internal fun qrFormat(mask: Int): Int {
    val data = (1 shl 3) or mask
    var rest = data
    repeat(10) { rest = (rest shl 1) xor ((rest ushr 9) * 0x537) }
    return ((data shl 10) or rest) xor 0x5412
}

private fun codewords(bytes: ByteArray, room: Int): IntArray {
    val bits = ArrayList<Int>(room * 8)
    fun put(value: Int, n: Int) = (n - 1 downTo 0).forEach { bits += (value ushr it) and 1 }
    put(4, 4) // byte mode
    put(bytes.size, 8)
    for (b in bytes) put(b.toInt() and 0xFF, 8)
    put(0, minOf(4, room * 8 - bits.size))
    put(0, (8 - bits.size % 8) % 8)
    var pad = 0xEC
    while (bits.size < room * 8) {
        put(pad, 8)
        pad = pad xor 0xEC xor 0x11
    }
    return IntArray(room) { i -> (0 until 8).fold(0) { v, k -> (v shl 1) or bits[i * 8 + k] } }
}

private fun masked(mask: Int, x: Int, y: Int): Boolean =
    when (mask) {
        0 -> (x + y) % 2
        1 -> y % 2
        2 -> x % 3
        3 -> (x + y) % 3
        4 -> (x / 3 + y / 2) % 2
        5 -> x * y % 2 + x * y % 3
        6 -> (x * y % 2 + x * y % 3) % 2
        else -> ((x + y) % 2 + x * y % 3) % 2
    } == 0

/** The standard's four rules: runs, blocks, patterns like a finder, and the share of dark modules. */
private fun penalty(m: Array<BooleanArray>): Int {
    val n = m.size
    var sum = 0
    val finder = listOf("10111010000", "00001011101")
    for (across in listOf(true, false)) for (i in 0 until n) {
        val line = String(CharArray(n) { j -> if (if (across) m[i][j] else m[j][i]) '1' else '0' })
        for (run in Regex("0{5,}|1{5,}").findAll(line)) sum += run.value.length - 2
        for (at in 0..n - 11) if (finder.any { line.startsWith(it, at) }) sum += 40
    }
    for (y in 0 until n - 1) for (x in 0 until n - 1) if (
        m[y][x] == m[y][x + 1] && m[y][x] == m[y + 1][x] && m[y][x] == m[y + 1][x + 1]
    )
        sum += 3
    return sum + abs(m.sumOf { row -> row.count { it } } * 20 - n * n * 10) / (n * n) * 10
}

/** The modules of [text]'s QR code by row, true for dark; null when it is too long. */
internal fun qrCode(text: String): Array<BooleanArray>? {
    val bytes = text.encodeToByteArray()
    val v = DATA.indexOfFirst { bytes.size + 2 <= it }
    if (v < 0) return null
    val n = 21 + 4 * v
    val dark = Array(n) { BooleanArray(n) }
    val fixed = Array(n) { BooleanArray(n) }
    fun set(x: Int, y: Int, on: Boolean) {
        if (x !in 0 until n || y !in 0 until n) return
        dark[y][x] = on
        fixed[y][x] = true
    }
    for (i in 0 until n) {
        set(6, i, i % 2 == 0)
        set(i, 6, i % 2 == 0)
    }
    fun rings(cx: Int, cy: Int, reach: Int, light: Set<Int>) {
        for (dy in -reach..reach) for (dx in -reach..reach) set(cx + dx, cy + dy, maxOf(abs(dx), abs(dy)) !in light)
    }
    for ((x, y) in listOf(3 to 3, n - 4 to 3, 3 to n - 4)) rings(x, y, 4, setOf(2, 4))
    if (v > 0) rings(n - 7, n - 7, 2, setOf(1))
    fun format(mask: Int) {
        val bits = qrFormat(mask)
        fun bit(i: Int) = (bits ushr i) and 1 == 1
        for (i in 0..14) {
            when {
                i < 6 -> set(8, i, bit(i))
                i < 8 -> set(8, i + 1, bit(i))
                i == 8 -> set(7, 8, bit(i))
                else -> set(14 - i, 8, bit(i))
            }
            if (i < 8) set(n - 1 - i, 8, bit(i)) else set(8, n - 15 + i, bit(i))
        }
        set(8, n - 8, true)
    }
    format(0) // takes its places before the data goes round them
    val data = codewords(bytes, DATA[v])
    val all = data + qrCheck(data, CHECK[v])
    var i = 0
    var up = true
    var right = n - 1
    while (right > 0) {
        if (right == 6) right--
        for (step in 0 until n) for (x in listOf(right, right - 1)) {
            val y = if (up) n - 1 - step else step
            if (fixed[y][x]) continue
            dark[y][x] = i < all.size * 8 && (all[i / 8] ushr (7 - i % 8)) and 1 == 1 // the few left over stay light
            i++
        }
        up = !up
        right -= 2
    }
    fun flip(mask: Int) {
        for (y in 0 until n) for (x in 0 until n) if (!fixed[y][x] && masked(mask, x, y)) dark[y][x] = !dark[y][x]
    }
    fun apply(mask: Int) {
        flip(mask)
        format(mask)
    }
    val best =
        (0..7).minBy { mask ->
            apply(mask)
            penalty(dark).also { flip(mask) }
        }
    apply(best)
    return dark
}

/** [text] as a QR code, dark on white with the four light modules around it a camera needs. */
@Composable
internal fun QrImage(text: String, modifier: Modifier) {
    val code = remember(text) { qrCode(text) } ?: return
    Canvas(modifier.semanticsLabel("QR code")) {
        drawRoundRect(Color.White, cornerRadius = CornerRadius(Radius.cardSm.toPx()))
        val cell = floor(size.minDimension / (code.size + 8)) // whole pixels: no seams between modules
        val from = floor((size.minDimension - cell * code.size) / 2)
        for ((y, row) in code.withIndex()) for ((x, on) in row.withIndex()) if (on)
            drawRect(Color.Black, Offset(from + x * cell, from + y * cell), Size(cell, cell))
    }
}
