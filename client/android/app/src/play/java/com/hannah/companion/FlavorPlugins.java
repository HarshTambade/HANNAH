package com.hannah.companion;

import com.getcapacitor.Plugin;

import java.util.Collections;
import java.util.List;

/**
 * The Google Play build adds no plugins of its own. Phone control (an
 * AccessibilityService) is only in the sideload build: Play allows that API
 * only for accessibility tools. See src/sideload.
 */
final class FlavorPlugins {
    static final List<Class<? extends Plugin>> PLUGINS = Collections.emptyList();

    private FlavorPlugins() {}
}
