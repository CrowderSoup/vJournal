plugins {
    id("com.android.application")
}

// Release builds are signed with the key whose fingerprint the site serves
// at /.well-known/assetlinks.json (ANDROID_CERT_SHA256). Without these the
// release APK comes out unsigned, which still proves the build works.
val keystore = System.getenv("VJOURNAL_KEYSTORE")

android {
    namespace = "com.crowdersoup.vjournal"
    compileSdk = 35

    defaultConfig {
        applicationId = "com.crowdersoup.vjournal"
        minSdk = 24
        targetSdk = 35
        // CI passes its run number, so every build installs over the last.
        versionCode = (System.getenv("VJOURNAL_VERSION_CODE") ?: "1").toInt()
        versionName = "1.0.${System.getenv("VJOURNAL_VERSION_CODE") ?: "0"}"
    }

    signingConfigs {
        if (keystore != null) {
            create("release") {
                storeFile = file(keystore)
                storePassword = System.getenv("VJOURNAL_KEYSTORE_PASSWORD")
                keyAlias = System.getenv("VJOURNAL_KEY_ALIAS") ?: "vjournal"
                keyPassword = System.getenv("VJOURNAL_KEY_PASSWORD") ?: System.getenv("VJOURNAL_KEYSTORE_PASSWORD")
            }
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            if (keystore != null) signingConfig = signingConfigs.getByName("release")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
}

dependencies {
    implementation("com.google.androidbrowserhelper:androidbrowserhelper:2.6.2")
}
