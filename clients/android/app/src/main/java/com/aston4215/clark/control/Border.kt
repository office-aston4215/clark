package com.aston4215.clark.control

import android.content.Context
import android.graphics.drawable.GradientDrawable
import android.hardware.display.DisplayManager
import android.view.Display
import android.view.RoundedCorner
import android.view.View
import android.view.WindowManager.LayoutParams
import androidx.compose.ui.graphics.toArgb
import com.aston4215.clark.Form
import com.aston4215.clark.ui.C

/** The in-control border's width on every edge (board A-37). */
private const val BORDER_DP = 4f

/**
 * The in-control border (D-CV, board A-37): a red (token `control`, RGB 255, 0, 0) line `BORDER_DP` wide on every edge
 * of the screen, following the screen's rounded corners, with no label, in an overlay of its own, separate from the
 * input hold, never touchable or focusable. The stroke is drawn inside the view's bounds; the middle stays transparent.
 */
fun borderView(context: Context): Pair<View, LayoutParams> =
    View(context).apply { background = context.borderLine() } to overlay(SHOWN_FLAGS)

/** The line itself: a ring on the watch, whose whole edge is round. */
internal fun Context.borderLine() =
    GradientDrawable().apply {
        setStroke(dp(BORDER_DP), C.control.toArgb())
        if (Form.WATCH) shape = GradientDrawable.OVAL
        else
            cornerRadius =
                (runCatching { // the panel's own corner; none reported: square
                        getSystemService(DisplayManager::class.java)
                            .getDisplay(Display.DEFAULT_DISPLAY)
                            .getRoundedCorner(RoundedCorner.POSITION_TOP_LEFT)
                            ?.radius
                    }
                        .getOrNull() ?: 0)
                    .toFloat()
    }
