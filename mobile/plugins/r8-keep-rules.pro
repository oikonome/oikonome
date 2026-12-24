# The app's own R8 keep rules. plugins/with-android-r8-optimize.js copies
# this file into the generated android/app/proguard-rules.pro at prebuild.
#
# Every rule here costs a little of what R8 may shrink, optimize and rename,
# so each one names the exact class member it protects and says why R8
# cannot see the need on its own. Prefer forbidding optimization of a single
# member (`-keepclassmembers,allowobfuscation,allowshrinking`) over keeping a
# class, and never keep a whole package. What breaks depends on the R8
# release doing the build, so a rule that the current one does not need is
# still stated with the release that does.

# expo-modules-core: a record with no generated introspection data is filled
# in by reflection, which reads each property's @Field annotation and asks
# it for its key. The only objects that ever implement that annotation are
# the proxies the runtime makes, so the R8 bundled with Android Gradle
# plugin 8.x decides the annotation is never instantiated, drops the place
# its value is stored, and turns the read into an unconditional
# NullPointerException. Every native call taking such a record then fails
# before it starts; here that is the passkey library's request, so passkey
# sign-in reports that no key answered. Keeping the annotation (renaming
# allowed) tells R8 it does exist at run time.
-keep,allowobfuscation @interface expo.modules.kotlin.records.Field {
    java.lang.String key();
}

# react-native-screens: three views read a field from a method the Android
# view constructor calls before the subclass has assigned it. The field is
# declared non-null and assigned exactly once, so R8 9.x concludes it can
# never be null and deletes the `!= null` guard the library wrote for that
# first call; the view then hands a null frame callback to the choreographer
# and the app dies while drawing its first screen. (The R8 bundled with
# Android Gradle plugin 8.x leaves the guard alone.) Forbidding optimization
# of the field keeps the guard. The field may still be renamed, and goes
# with its class when the class is unused.
-keepclassmembers,allowobfuscation,allowshrinking class com.swmansion.rnscreens.ScreenContainer {
    private android.view.Choreographer$FrameCallback layoutCallback;
}
-keepclassmembers,allowobfuscation,allowshrinking class com.swmansion.rnscreens.CustomToolbar {
    private android.view.Choreographer$FrameCallback layoutCallback;
}
-keepclassmembers,allowobfuscation,allowshrinking class com.swmansion.rnscreens.gamma.tabs.host.TabsHost {
    private com.swmansion.rnscreens.gamma.tabs.host.TabsHostLayoutCoordinator layoutCoordinator;
}
