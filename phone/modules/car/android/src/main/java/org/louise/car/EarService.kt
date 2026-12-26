package org.louise.car

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import androidx.core.app.NotificationCompat
import androidx.core.app.ServiceCompat

/** ASKING WITH THE SCREEN LOCKED. Android gives a locked app silence for a microphone, but under a foreground
 *  service of that kind, begun while the app was open. It is there while the guide is on, and holds no microphone:
 *  that is opened by "Ask", for one question. */
class EarService : Service() {
  override fun onBind(intent: Intent?) = null

  override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
    if (intent?.action == ASK) {
      if (!Car.hears || !Car.press("speak")) stopSelf()
      return START_NOT_STICKY
    }
    try {
      ServiceCompat.startForeground(this, ID, notification(), if (Build.VERSION.SDK_INT >= 30) ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE else 0)
      Car.hears = true
    } catch (e: RuntimeException) {
      // the microphone is not allowed, or the app is no longer in front: the guide goes on, and is asked in the open app
      stopSelf()
    }
    return START_NOT_STICKY
  }

  /** On a locked screen it is shown whole: it says nothing of where the reader is. */
  private fun notification(): Notification {
    if (Build.VERSION.SDK_INT >= 26) getSystemService(NotificationManager::class.java)
      .createNotificationChannel(NotificationChannel(CHANNEL, "Ask with the screen locked", NotificationManager.IMPORTANCE_LOW)
        .apply { lockscreenVisibility = Notification.VISIBILITY_PUBLIC })
    val ask = PendingIntent.getService(this, 0, Intent(this, EarService::class.java).setAction(ASK), PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
    val open = packageManager.getLaunchIntentForPackage(packageName)?.let { PendingIntent.getActivity(this, 1, it, PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE) }
    return NotificationCompat.Builder(this, CHANNEL).setSmallIcon(R.drawable.louise_ask).setContentTitle("Ask Louise")
      .setContentText("Press Ask, and speak after the tone.").setContentIntent(open).addAction(R.drawable.louise_ask, "Ask", ask)
      .setOngoing(true).setSilent(true).setShowWhen(false).setCategory(NotificationCompat.CATEGORY_SERVICE)
      .setVisibility(NotificationCompat.VISIBILITY_PUBLIC).setForegroundServiceBehavior(NotificationCompat.FOREGROUND_SERVICE_IMMEDIATE).build()
  }

  /** The app was swept away: there is nobody to ask. */
  override fun onTaskRemoved(rootIntent: Intent?) = stopSelf()

  override fun onDestroy() {
    Car.hears = false
    super.onDestroy()
  }

  companion object {
    const val ASK = "org.louise.car.ASK"
    const val CHANNEL = "ask"
    const val ID = 7301
    /** Not startForegroundService: the app is in front, and one refused is then no crash. */
    fun open(context: Context) { try { context.startService(Intent(context, EarService::class.java)) } catch (e: IllegalStateException) { Car.hears = false } }
    fun close(context: Context) { context.stopService(Intent(context, EarService::class.java)) }
  }
}
