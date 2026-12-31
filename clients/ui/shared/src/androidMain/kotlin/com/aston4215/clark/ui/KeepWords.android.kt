package com.aston4215.clark.ui

import androidx.compose.ui.platform.Clipboard

/** Android keeps words with `WordBreak.Phrase` (minSdk 34): no joiners to add or strip. */
actual fun keepWords(text: String): String = text

actual fun strippingClipboard(inner: Clipboard): Clipboard = inner

actual fun plainClip(text: String): androidx.compose.ui.platform.ClipEntry =
    androidx.compose.ui.platform.ClipEntry(android.content.ClipData.newPlainText("Clark", text))

@androidx.compose.runtime.Composable
actual fun ChatScrollbar(
    list: androidx.compose.foundation.lazy.LazyListState,
    modifier: androidx.compose.ui.Modifier,
) {}

actual val phraseBreak: androidx.compose.ui.text.style.LineBreak =
    androidx.compose.ui.text.style.LineBreak.Paragraph.copy(
        wordBreak = androidx.compose.ui.text.style.LineBreak.WordBreak.Phrase
    )

actual val codeFont: androidx.compose.ui.text.font.FontFamily = androidx.compose.ui.text.font.FontFamily.Monospace
