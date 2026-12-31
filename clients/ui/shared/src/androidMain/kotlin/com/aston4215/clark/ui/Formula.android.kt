package com.aston4215.clark.ui

import android.graphics.Bitmap
import android.graphics.Canvas
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import ru.noties.jlatexmath.JLatexMathDrawable

// jlatexmath-android loads its fonts through JLatexMathInitProvider, which its manifest merges into the app.
actual fun formulaImage(latex: String, sizePx: Float, argb: Int): ImageBitmap? =
    cachedFormula(latex, sizePx, argb) {
        val d = JLatexMathDrawable.builder(latex).textSize(sizePx).color(argb).background(0).build()
        val w = d.intrinsicWidth
        val h = d.intrinsicHeight
        if (w !in 1..FORMULA_MAX_SIDE || h !in 1..FORMULA_MAX_SIDE) null
        else
            Bitmap.createBitmap(w, h, Bitmap.Config.ARGB_8888)
                .also { bitmap ->
                    d.setBounds(0, 0, w, h)
                    d.draw(Canvas(bitmap))
                }
                .asImageBitmap()
    }
