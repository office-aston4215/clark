package com.aston4215.clark.ui

import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.toComposeImageBitmap
import java.awt.Color
import java.awt.RenderingHints
import java.awt.image.BufferedImage
import org.scilab.forge.jlatexmath.TeXConstants
import org.scilab.forge.jlatexmath.TeXFormula

actual fun formulaImage(latex: String, sizePx: Float, argb: Int): ImageBitmap? =
    cachedFormula(latex, sizePx, argb) {
        val icon = TeXFormula(latex).createTeXIcon(TeXConstants.STYLE_DISPLAY, sizePx)
        icon.setForeground(Color(argb, true))
        val w = icon.iconWidth
        val h = icon.iconHeight
        if (w !in 1..FORMULA_MAX_SIDE || h !in 1..FORMULA_MAX_SIDE) null
        else
            BufferedImage(w, h, BufferedImage.TYPE_INT_ARGB)
                .also { image ->
                    val g = image.createGraphics()
                    try {
                        g.setRenderingHint(RenderingHints.KEY_ANTIALIASING, RenderingHints.VALUE_ANTIALIAS_ON)
                        g.setRenderingHint(RenderingHints.KEY_TEXT_ANTIALIASING, RenderingHints.VALUE_TEXT_ANTIALIAS_ON)
                        icon.paintIcon(null, g, 0, 0)
                    } finally {
                        g.dispose()
                    }
                }
                .toComposeImageBitmap()
    }
