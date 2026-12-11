package com.hannah.companion;

import com.getcapacitor.Plugin;

import java.util.Collections;
import java.util.List;

/** Plugins only the sideload build has: phone control through HannahControlService. */
final class FlavorPlugins {
    static final List<Class<? extends Plugin>> PLUGINS = Collections.singletonList(HannahControlPlugin.class);

    private FlavorPlugins() {}
}
