package com.hannah.companion;

import android.os.Bundle;

import com.getcapacitor.BridgeActivity;
import com.getcapacitor.Plugin;

public class MainActivity extends BridgeActivity {
    @Override
    public void onCreate(Bundle savedInstanceState) {
        // App-local plugins are registered before the bridge starts.
        registerPlugin(HannahPhonePlugin.class);
        registerPlugin(HannahWakePlugin.class);
        // This build flavor's own plugins (src/play or src/sideload): phone control exists only in the sideload build.
        for (Class<? extends Plugin> plugin : FlavorPlugins.PLUGINS) registerPlugin(plugin);
        super.onCreate(savedInstanceState);
    }
}
