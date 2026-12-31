package com.aston4215.clark.control

import android.content.Context
import android.content.res.ColorStateList
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.os.SystemClock
import android.util.TypedValue
import android.view.Gravity
import android.view.View
import android.view.WindowInsets
import android.view.WindowManager
import android.view.WindowManager.LayoutParams
import android.widget.Chronometer
import android.widget.FrameLayout
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.TextView
import androidx.compose.ui.graphics.toArgb
import androidx.compose.ui.unit.Dp
import com.aston4215.clark.R
import com.aston4215.clark.ui.C
import com.aston4215.clark.ui.Radius
import com.aston4215.clark.ui.barScale
import com.aston4215.clark.ui.talkLabel
import com.aston4215.clark.voice.Talking
import kotlin.math.roundToInt

// The overlay cards over other apps (boards A-36 PhoneUseNoticePhone, A-3B TalkingPhone), drawn with Views in the
// accessibility service's own overlay windows (Notice.kt). The colours are the shared tokens (`C`) as Android ints.

internal val FG = C.fg.toArgb()
internal val FG3 = C.fg3.toArgb()
internal val TINT3 = C.tint3.toArgb()
internal val TINT4 = C.tint4.toArgb()
internal val BLACK = C.black.toArgb()
private val LINE_SOLID = C.lineSolid.toArgb()
private val DANGER = C.danger.toArgb()
private val CARD = C.overlay.toArgb()

internal fun Context.dp(v: Float) = (v * resources.displayMetrics.density).roundToInt()

/** A shared `Dp` token (`Radius`) in pixels. */
internal fun Context.px(v: Dp) = dp(v.value).toFloat()

/** The boards' overlay card: 0.9 dark, a tint-3 hairline, radius 12; no shadow (owner: no haze or wide glow). */
internal fun Context.card() =
    GradientDrawable().apply {
        setColor(CARD)
        cornerRadius = px(Radius.x2)
        setStroke(dp(1f), TINT3)
    }

private fun Context.round(color: Int, stroke: Int? = null) =
    GradientDrawable().apply {
        shape = GradientDrawable.OVAL
        setColor(color)
        stroke?.let { setStroke(dp(1f), it) }
    }

internal fun Context.text(size: Float, color: Int, weight: Int = 400, line: String = "") =
    TextView(this).apply {
        text = line
        setTextSize(TypedValue.COMPLEX_UNIT_SP, size)
        setTextColor(color)
        typeface = Typeface.create(Typeface.DEFAULT, weight, false)
        fontFeatureSettings = "tnum"
        isSingleLine = true
    }

/** The status bar's height: the boards put the cards 6 under it. */
internal fun Context.statusBar() = runCatching {
    getSystemService(WindowManager::class.java)
        .maximumWindowMetrics
        .windowInsets
        .getInsetsIgnoringVisibility(WindowInsets.Type.statusBars() or WindowInsets.Type.displayCutout())
        .top
}
    .getOrDefault(0)

/** A card at the top, 8 from each side and 6 under the status bar, as wide as the screen less those. */
internal fun Context.topCard(flags: Int) =
    overlay(
            flags,
            getSystemService(WindowManager::class.java).maximumWindowMetrics.bounds.width() - 2 * dp(8f),
            LayoutParams.WRAP_CONTENT,
        )
        .apply {
            gravity = Gravity.TOP or Gravity.CENTER_HORIZONTAL
            y = statusBar() + dp(6f)
        }

/** The talking pill's flags: touchable for Mute and End, never focusable; touches outside it go to the app below. */
const val PILL_FLAGS =
    LayoutParams.FLAG_NOT_FOCUSABLE or LayoutParams.FLAG_LAYOUT_IN_SCREEN or LayoutParams.FLAG_NOT_TOUCH_MODAL

/**
 * Board A-3B: the talking pill under the status bar while this phone talks with Clark (not a call: that has its own
 * screen). 64 tall: the mark in a 40 circle, "Clark is speaking" and the talk's time, the voice bars while Clark
 * speaks, Mute and End (40). ponytail: its width is the screen's when shown; a rotation meanwhile keeps the old one.
 */
class TalkPill(context: Context, onMute: () -> Unit, onEnd: () -> Unit) {
    private val title = context.text(14f, FG, 600)
    private val time =
        Chronometer(context).apply {
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 12f)
            setTextColor(FG3)
            fontFeatureSettings = "tnum"
            format = "Talk · %s"
        }
    private val bars =
        listOf(8f, 16f, 24f, 14f, 20f, 10f).mapIndexed { i, h ->
            View(context).apply {
                background =
                    GradientDrawable().apply {
                        setColor(FG)
                        cornerRadius = context.px(Radius.xs)
                    }
                // 3 apart; the first sits the row's gap (12) from the text
                layoutParams =
                    LinearLayout.LayoutParams(context.dp(3f), context.dp(h)).apply {
                        if (i > 0) marginStart = context.dp(3f)
                    }
            }
        }
    private val mute =
        ImageView(context).apply {
            setImageResource(R.drawable.ic_mic)
            scaleType = ImageView.ScaleType.CENTER
            setOnClickListener { onMute() }
        }
    private var since = -1L

    val view: View =
        LinearLayout(context).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            background = context.card()
            setPadding(context.dp(12f), 0, context.dp(12f), 0)
            minimumHeight = context.dp(64f)
            val gap = context.dp(12f)
            fun LinearLayout.LayoutParams.gapped() = apply { marginStart = gap }
            addView(
                FrameLayout(context).apply {
                    background = context.round(BLACK, LINE_SOLID)
                    addView(
                        ImageView(context).apply { setImageResource(R.drawable.ic_clark) },
                        FrameLayout.LayoutParams(context.dp(27f), context.dp(27f), Gravity.CENTER),
                    )
                },
                LinearLayout.LayoutParams(context.dp(40f), context.dp(40f)),
            )
            addView(
                LinearLayout(context).apply {
                    orientation = LinearLayout.VERTICAL
                    addView(title)
                    addView(
                        time,
                        LinearLayout.LayoutParams(
                                LinearLayout.LayoutParams.WRAP_CONTENT,
                                LinearLayout.LayoutParams.WRAP_CONTENT,
                            )
                            .apply { topMargin = context.dp(2f) },
                    )
                },
                LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f).gapped(),
            )
            addView(
                LinearLayout(context).apply {
                    gravity = Gravity.CENTER_VERTICAL
                    bars.forEach { addView(it) }
                },
                LinearLayout.LayoutParams(LinearLayout.LayoutParams.WRAP_CONTENT, context.dp(26f)).gapped(),
            )
            addView(mute, LinearLayout.LayoutParams(context.dp(40f), context.dp(40f)).gapped())
            addView(
                ImageView(context).apply {
                    setImageResource(R.drawable.ic_close)
                    scaleType = ImageView.ScaleType.CENTER
                    background = context.round(DANGER)
                    contentDescription = "End talk"
                    setOnClickListener { onEnd() }
                },
                LinearLayout.LayoutParams(context.dp(40f), context.dp(40f)).gapped(),
            )
        }

    val params: LayoutParams = context.topCard(PILL_FLAGS).apply { height = context.dp(64f) }

    /**
     * Draws `talk`: Clark speaking or listening, the time since it started, Mute lit (the in-call key's look) when on.
     */
    fun draw(talk: Talking) {
        title.text = talkLabel(talk.state)
        if (talk.since != since) {
            since = talk.since
            time.base = SystemClock.elapsedRealtime() - (System.currentTimeMillis() - talk.since)
            time.start()
        }
        val context = view.context
        mute.background = context.round(if (talk.muted) FG else TINT3)
        mute.imageTintList = ColorStateList.valueOf(if (talk.muted) BLACK else FG)
        mute.contentDescription = if (talk.muted) "Unmute" else "Mute"
    }

    /** The talk's sound now (`TalkNow.level`). */
    fun level(value: Float) = bars.forEachIndexed { i, bar -> bar.scaleY = barScale(value, i) }

    init {
        level(0f)
    } // a new pill's bars stand still

    /** The window goes: its clock stops with it. */
    fun stop() = time.stop()
}
