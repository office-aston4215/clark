@file:OptIn(androidx.compose.ui.ExperimentalComposeUiApi::class)

package com.aston4215.clark.ui

import androidx.compose.ui.platform.ClipEntry
import androidx.compose.ui.platform.Clipboard
import androidx.compose.ui.platform.asAwtTransferable
import java.awt.datatransfer.DataFlavor
import java.awt.datatransfer.StringSelection

actual fun keepWords(text: String): String = KeepWords.join(text)

actual fun strippingClipboard(inner: Clipboard): Clipboard =
    object : Clipboard by inner {
        override suspend fun setClipEntry(clipEntry: ClipEntry?) {
            val text = runCatching {
                clipEntry?.asAwtTransferable?.getTransferData(DataFlavor.stringFlavor) as? String
            }
                .getOrNull()
            inner.setClipEntry(
                if (text == null || KeepWords.JOINER !in text) clipEntry
                else ClipEntry(StringSelection(KeepWords.strip(text)))
            )
        }
    }

actual fun plainClip(text: String): ClipEntry = ClipEntry(StringSelection(text))

@androidx.compose.runtime.Composable
actual fun ChatScrollbar(list: androidx.compose.foundation.lazy.LazyListState, modifier: androidx.compose.ui.Modifier) =
    androidx.compose.foundation.VerticalScrollbar(
        androidx.compose.foundation.rememberScrollbarAdapter(list),
        modifier,
        reverseLayout = true,
    )

actual val phraseBreak: androidx.compose.ui.text.style.LineBreak = androidx.compose.ui.text.style.LineBreak.Paragraph

@OptIn(androidx.compose.ui.text.ExperimentalTextApi::class)
actual val codeFont: androidx.compose.ui.text.font.FontFamily =
    androidx.compose.ui.text.font.FontFamily(androidx.compose.ui.text.platform.SystemFont("Cascadia Mono"))
