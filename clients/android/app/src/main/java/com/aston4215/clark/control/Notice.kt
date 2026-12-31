package com.aston4215.clark.control

import android.accessibilityservice.AccessibilityServiceInfo
import android.animation.ObjectAnimator
import android.annotation.SuppressLint
import android.content.Context
import android.graphics.PixelFormat
import android.graphics.drawable.GradientDrawable
import android.graphics.text.LineBreaker
import android.text.TextUtils
import android.util.TypedValue
import android.view.Gravity
import android.view.MotionEvent
import android.view.View
import android.view.WindowManager
import android.view.WindowManager.LayoutParams
import android.view.animation.LinearInterpolator
import android.widget.FrameLayout
import android.widget.ImageView
import android.widget.LinearLayout
import com.aston4215.clark.IN_USE_INPUT_SECONDS
import com.aston4215.clark.NOTICE_SECONDS
import com.aston4215.clark.R
import com.aston4215.clark.ui.Radius
import kotlin.math.roundToInt

/**
 * Whether the notice goes first (D-J): the screen is on and unlocked, however long ago the last touch was: an owner who
 * reads or watches touches nothing. A phone that Clark's own entry just unlocked was not in use, unless the owner's
 * input is recent: they locked it, or took it back, a moment ago.
 */
fun inUse(screenOn: Boolean, locked: Boolean, clarksUnlock: Boolean, lastInputMs: Long?, nowMs: Long) =
    screenOn &&
        !locked &&
        (!clarksUnlock || (lastInputMs != null && nowMs - lastInputMs <= IN_USE_INPUT_SECONDS * 1000L))

/**
 * A touch of no input device was injected: a real touchscreen's id is above 0 (AOSP EventHub), MotionEventInjector's is
 * 0 or -1 by the Android version.
 */
fun injected(deviceId: Int) = deviceId <= 0

/**
 * Hears that the owner touched the screen, never where: a one-pixel window with FLAG_WATCH_OUTSIDE_TOUCH, which lets
 * every touch pass. An accessibility service hears touches itself only during touch exploration.
 */
@SuppressLint("ClickableViewAccessibility")
fun earView(context: Context, touched: () -> Unit): Pair<View, LayoutParams> =
    View(context).apply {
        setOnTouchListener { _, e ->
            if (e.actionMasked == MotionEvent.ACTION_OUTSIDE) touched()
            false
        }
    } to
        overlay(
                LayoutParams.FLAG_NOT_FOCUSABLE or
                    LayoutParams.FLAG_NOT_TOUCH_MODAL or
                    LayoutParams.FLAG_WATCH_OUTSIDE_TOUCH,
                1,
                1,
            )
            .apply { gravity = Gravity.TOP or Gravity.START }

/**
 * An accessibility overlay window over the whole screen, system bars and cutout included: never focusable; touchable
 * only for the input hold. The accessibility service's own window type, so the tree still reads the windows below it,
 * and `takeScreenshotOfWindow` leaves it out.
 */
fun overlay(flags: Int, width: Int = LayoutParams.MATCH_PARENT, height: Int = LayoutParams.MATCH_PARENT) =
    LayoutParams(width, height, LayoutParams.TYPE_ACCESSIBILITY_OVERLAY, flags, PixelFormat.TRANSLUCENT).apply {
        layoutInDisplayCutoutMode = LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_ALWAYS
        fitInsetsTypes = 0
    }

/** The notice's and the border's flags: never touchable. */
const val SHOWN_FLAGS =
    LayoutParams.FLAG_NOT_FOCUSABLE or LayoutParams.FLAG_LAYOUT_IN_SCREEN or LayoutParams.FLAG_NOT_TOUCHABLE

/**
 * The input hold's flags: touchable, and it keeps the screen on, so a screen timeout during a long session is never
 * read as the side key's take-back.
 */
const val HOLD_FLAGS =
    LayoutParams.FLAG_NOT_FOCUSABLE or LayoutParams.FLAG_LAYOUT_IN_SCREEN or LayoutParams.FLAG_KEEP_SCREEN_ON

/** `flags` with only FLAG_NOT_TOUCHABLE changed: off while touchable. */
fun touchable(flags: Int, on: Boolean) =
    if (on) flags and LayoutParams.FLAG_NOT_TOUCHABLE.inv() else flags or LayoutParams.FLAG_NOT_TOUCHABLE

/** The service's `flags` with only the touch lock's changed. */
fun touchLocked(flags: Int, on: Boolean) =
    AccessibilityServiceInfo.FLAG_REQUEST_TOUCH_EXPLORATION_MODE.let {
        if (on) flags or it else flags and it.inv()
    }

/**
 * The 3 s notice (D-J, board A-36): the Windows notice's card at the top. "Clark · now", "Clark will take control in 3
 * s", a 4 bar that empties over NOTICE_SECONDS and the side key's hint; no buttons. [purpose]: what the control is for,
 * under the title.
 */
fun noticeView(context: Context, purpose: String?): Pair<View, LayoutParams> =
    with(context) {
        val bar =
            View(this).apply {
                background =
                    GradientDrawable().apply {
                        setColor(FG)
                        cornerRadius = px(Radius.xs)
                    }
                pivotX = 0f
            }
        val title = text(14f, FG, 600, getString(R.string.control_notice, NOTICE_SECONDS))
        val card =
            LinearLayout(this).apply {
                orientation = LinearLayout.VERTICAL
                background = card()
                setPadding(dp(16f), dp(14f), dp(16f), dp(14f))
                addView(
                    LinearLayout(context).apply {
                        gravity = Gravity.CENTER_VERTICAL
                        addView(
                            ImageView(context).apply { setImageResource(R.drawable.ic_clark) },
                            LinearLayout.LayoutParams(dp(15f), dp(15f)),
                        )
                        addView(
                            text(12f, FG3, line = "Clark"),
                            LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f).apply {
                                marginStart = dp(8f)
                            },
                        )
                        addView(text(12f, FG3, line = "now"))
                    }
                )
                addView(
                    title,
                    LinearLayout.LayoutParams(
                            LinearLayout.LayoutParams.WRAP_CONTENT,
                            LinearLayout.LayoutParams.WRAP_CONTENT,
                        )
                        .apply { topMargin = dp(8f) },
                )
                if (purpose != null)
                    addView(
                        text(13f, FG3, line = purpose).apply { ellipsize = TextUtils.TruncateAt.END },
                        LinearLayout.LayoutParams(
                                LinearLayout.LayoutParams.MATCH_PARENT,
                                LinearLayout.LayoutParams.WRAP_CONTENT,
                            )
                            .apply { topMargin = dp(2f) },
                    )
                addView(
                    FrameLayout(context).apply {
                        background =
                            GradientDrawable().apply {
                                setColor(TINT4)
                                cornerRadius = px(Radius.xs)
                            }
                        clipToOutline = true
                        addView(
                            bar,
                            FrameLayout.LayoutParams(
                                FrameLayout.LayoutParams.MATCH_PARENT,
                                FrameLayout.LayoutParams.MATCH_PARENT,
                            ),
                        )
                    },
                    LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, dp(4f)).apply {
                        topMargin = dp(12f)
                    },
                )
                addView(
                    text(12f, FG3, line = getString(R.string.control_hint)),
                    LinearLayout.LayoutParams(
                            LinearLayout.LayoutParams.WRAP_CONTENT,
                            LinearLayout.LayoutParams.WRAP_CONTENT,
                        )
                        .apply { topMargin = dp(8f) },
                )
            }
        for (gone in 1 until NOTICE_SECONDS) card.postDelayed(
            { title.text = context.getString(R.string.control_notice, NOTICE_SECONDS - gone) },
            gone * 1000L,
        )
        ObjectAnimator.ofFloat(bar, View.SCALE_X, 1f, 0f).apply {
            duration = NOTICE_SECONDS * 1000L
            interpolator = LinearInterpolator()
            start()
        }
        card to topCard(SHOWN_FLAGS)
    }

/**
 * The watch's notice (approved picture): the whole round screen black in the red ring, the wolf, the title that counts
 * down, the purpose in two lines at most, and Stop ([onStop]). It takes the owner's touches and keeps the screen on.
 * Every size is a share of the screen's width, text at least 12 sp and Stop at least 48 dp, as `WatchScreens`; the wolf
 * gives way to large text.
 */
fun watchNoticeView(context: Context, purpose: String?, onStop: () -> Unit): Pair<View, LayoutParams> =
    with(context) {
        val d = getSystemService(WindowManager::class.java).maximumWindowMetrics.bounds.width()
        fun part(share: Float) = (d * share).roundToInt()
        fun words(share: Float, color: Int, weight: Int, line: String) =
            text(1f, color, weight, line).apply {
                val size = maxOf(12f, d / resources.displayMetrics.density * share)
                setTextSize(TypedValue.COMPLEX_UNIT_SP, size)
                setLineHeight(TypedValue.COMPLEX_UNIT_SP, size * 1.32f)
                isSingleLine = false
                gravity = Gravity.CENTER
            }
        fun row(
            height: Int = LinearLayout.LayoutParams.WRAP_CONTENT,
            width: Int = LinearLayout.LayoutParams.MATCH_PARENT,
            top: Int = 0,
        ) = LinearLayout.LayoutParams(width, height).apply { topMargin = top }
        val stop = maxOf(part(.2f), dp(48f))
        val title =
            words(.071f, FG, 600, getString(R.string.control_notice, NOTICE_SECONDS)).apply {
                breakStrategy = LineBreaker.BREAK_STRATEGY_BALANCED
            } // "Clark will take / control in 3 s"
        val page =
            LinearLayout(this).apply {
                orientation = LinearLayout.VERTICAL
                gravity = Gravity.CENTER_HORIZONTAL
                background = borderLine().apply { setColor(BLACK) }
                setPadding(part(.12f), part(.085f), part(.12f), part(.233f) - stop / 2)
                addView(
                    ImageView(context).apply { setImageResource(R.drawable.ic_clark) },
                    row(0, part(.19f)).apply { weight = 1f },
                )
                addView(title, row())
                if (!purpose.isNullOrBlank())
                    addView(
                        words(.053f, FG3, 400, purpose).apply {
                            maxLines = 2
                            ellipsize = TextUtils.TruncateAt.END
                        },
                        row(top = part(.01f)),
                    )
                addView(
                    words(.062f, FG, 600, "Stop").apply {
                        background =
                            GradientDrawable().apply {
                                setColor(TINT4)
                                cornerRadius = stop / 2f
                            }
                        setOnClickListener { onStop() }
                    },
                    row(stop, part(.5f), part(.03f)),
                )
            }
        for (gone in 1 until NOTICE_SECONDS) page.postDelayed(
            { title.text = context.getString(R.string.control_notice, NOTICE_SECONDS - gone) },
            gone * 1000L,
        )
        page to overlay(HOLD_FLAGS)
    }

/**
 * The input hold: an empty touchable window takes the owner's touches, and none reaches a window below. Its touches go
 * to `system`: one the system cancels was taken for the system's own gesture (back, home, recents, the shade;
 * InputManager.pilferPointers cancels it for every other window).
 */
@SuppressLint("ClickableViewAccessibility") // it takes every touch and clicks nothing
fun holdView(context: Context, system: SystemUse): Pair<View, LayoutParams> =
    View(context).apply {
        setOnTouchListener { _, e ->
            when (e.actionMasked) {
                MotionEvent.ACTION_DOWN -> system.down()
                MotionEvent.ACTION_UP -> system.up()
                MotionEvent.ACTION_CANCEL -> system.cancelled()
            }
            true
        }
    } to overlay(HOLD_FLAGS)
