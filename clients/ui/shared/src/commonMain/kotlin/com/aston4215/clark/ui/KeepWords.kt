package com.aston4215.clark.ui

import androidx.compose.ui.platform.Clipboard

/**
 * Korean never breaks inside a word (prototype KeepWords). Android 13+ does it with `WordBreak.Phrase` on the chat
 * style; the desktop puts a word joiner between a Hangul syllable and the syllable, letter or digit beside it ("3층",
 * "PC를") into the shown text, and copies leave without the joiners.
 */
object KeepWords {
    const val JOINER = '\u2060'

    private fun hangul(c: Char) = c in '\uAC00'..'\uD7A3'

    fun join(s: String): String {
        if (s.none(::hangul)) return s
        return buildString(s.length * 2) {
            for (c in s) {
                if (isNotEmpty() && last().isLetterOrDigit() && c.isLetterOrDigit() && (hangul(c) || hangul(last())))
                    append(JOINER)
                append(c)
            }
        }
    }

    fun strip(s: String): String = s.replace(JOINER.toString(), "")
}

/** The shown form of a message: joined on the desktop, as it is on Android (which uses `WordBreak.Phrase`). */
expect fun keepWords(text: String): String

/** A clipboard whose copied text leaves without [KeepWords.JOINER]. */
expect fun strippingClipboard(inner: Clipboard): Clipboard

/** Android: Hangul lines break between phrases, never inside a word; Windows keeps whole words by [keepWords]. */
expect val phraseBreak: androidx.compose.ui.text.style.LineBreak

/** The code font of a message: Cascadia Mono on Windows, the system's on the phone. */
expect val codeFont: androidx.compose.ui.text.font.FontFamily
