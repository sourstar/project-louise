package org.louise.car

import android.content.Context
import android.media.AudioManager
import android.media.ToneGenerator
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import com.facebook.react.bridge.Arguments
import com.facebook.react.bridge.ReactContext
import com.facebook.react.jstasks.HeadlessJsTaskConfig
import com.facebook.react.jstasks.HeadlessJsTaskContext

/** WHILE A QUESTION ASKED ON A LOCKED SCREEN IS ANSWERED the phone does not sleep and the app's timers run: a lost
 *  connection is opened again. React Native's own way is a "headless task"; it ends by itself after LONGEST. */
object Awake {
  const val LONGEST = 300_000L
  const val TASK = "ask"
  private var task: Int? = null
  private var lock: PowerManager.WakeLock? = null

  fun on(context: Context) {
    off(context)
    lock = context.getSystemService(PowerManager::class.java).newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "louise:ask").apply { setReferenceCounted(false); acquire(LONGEST) }
    (context as? ReactContext)?.takeIf { it.hasActiveReactInstance() }
      ?.let { task = HeadlessJsTaskContext.getInstance(it).startTask(HeadlessJsTaskConfig(TASK, Arguments.fromBundle(Bundle.EMPTY), LONGEST, true)) }
  }

  fun off(context: Context) {
    lock?.takeIf { it.isHeld }?.release()
    lock = null
    val now = task ?: return
    task = null
    (context as? ReactContext)?.let { HeadlessJsTaskContext.getInstance(it).finishTask(now) }
  }

  /** What a locked screen cannot show: speak now, heard, it did not work. */
  fun tone(name: String) {
    val (which, long) = when (name) {
      "speak" -> ToneGenerator.TONE_PROP_BEEP to 150
      "heard" -> ToneGenerator.TONE_PROP_ACK to 200
      else -> ToneGenerator.TONE_PROP_NACK to 400
    }
    // none can be had while the sound system is taken: the question goes on without
    val made = try { ToneGenerator(AudioManager.STREAM_MUSIC, 80) } catch (e: RuntimeException) { return }
    made.startTone(which, long)
    Handler(Looper.getMainLooper()).postDelayed({ made.release() }, long + 300L)
  }
}
