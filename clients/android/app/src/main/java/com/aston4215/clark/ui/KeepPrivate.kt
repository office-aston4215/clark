package com.aston4215.clark.ui

import android.view.View
import android.view.WindowManager
import android.view.WindowManager.LayoutParams.FLAG_SECURE
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.ui.platform.LocalView
import java.util.WeakHashMap

/** How many of a window's contents want it private now, by its root view. Main thread. */
private val wanted = WeakHashMap<View, Int>()

/**
 * While composed, no screenshot, recording or recents thumbnail of the window this is in: the activity's, or a dialog's
 * own (a popup is a window apart, and the activity's flag does not reach one already open).
 */
@Composable
fun KeepPrivate() {
    val view = LocalView.current
    DisposableEffect(view) {
        val root = view.rootView
        want(root, 1)
        onDispose { want(root, -1) }
    }
}

private fun want(root: View, by: Int) {
    val now = (wanted[root] ?: 0) + by
    wanted[root] = now
    val params = root.layoutParams as? WindowManager.LayoutParams ?: return
    params.flags = if (now > 0) params.flags or FLAG_SECURE else params.flags and FLAG_SECURE.inv()
    if (root.isAttachedToWindow) root.context.getSystemService(WindowManager::class.java).updateViewLayout(root, params)
}
