package com.hannah.companion;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

/**
 * Stop on the "HANNAH is using your phone" notification, and swiping it away.
 * Not exported: only HANNAH's own notification can send it.
 */
public class HannahControlStopReceiver extends BroadcastReceiver {
    @Override
    public void onReceive(Context context, Intent intent) {
        if (intent != null && HannahControlService.ACTION_STOP.equals(intent.getAction())) {
            HannahControlService.stopSession("You pressed Stop.");
        }
    }
}
