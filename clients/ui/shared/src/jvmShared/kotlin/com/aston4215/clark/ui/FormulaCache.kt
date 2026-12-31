package com.aston4215.clark.ui

import androidx.compose.ui.graphics.ImageBitmap

private data class FormulaKey(val latex: String, val px: Float, val argb: Int)

private val NONE = Any()
private val formulaCache =
    object : LinkedHashMap<FormulaKey, Any>(16, 0.75f, true) {
        override fun removeEldestEntry(eldest: MutableMap.MutableEntry<FormulaKey, Any>) = size > 128
    }

/** Largest side of a drawn formula, within Compose's layout constraints. */
internal const val FORMULA_MAX_SIDE = 8000

/**
 * Checks [FormulaLimit] before the renderer and keeps the 128 most recent results (failures too). One lock around the
 * render as well: jlatexmath keeps static state. // ponytail: global lock, per-key locks if formulas ever queue up
 */
internal fun cachedFormula(latex: String, px: Float, argb: Int, render: () -> ImageBitmap?): ImageBitmap? {
    if (!FormulaLimit.allows(latex)) return null
    synchronized(formulaCache) {
        return formulaCache.getOrPut(FormulaKey(latex, px, argb)) {
            try {
                render()
            } catch (_: Throwable) {
                null
            } ?: NONE // ParseException, StackOverflowError
        } as? ImageBitmap
    }
}
