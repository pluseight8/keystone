// SPDX-License-Identifier: Apache-2.0 OR MIT
package org.keystone.testvpn;

import android.app.Activity;
import android.content.Intent;
import android.net.VpnService;
import android.os.Build;
import android.os.Bundle;

/** Only exercise Android's normal VPN consent flow on the disposable API 35 AVD. */
public final class Consent extends Activity {
    static boolean fixture() {
        return Build.VERSION.SDK_INT == 35 && "ranchu".equals(Build.HARDWARE)
                && "x86_64".equals(Build.SUPPORTED_ABIS[0]);
    }

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        if (!fixture()) { finish(); return; }
        Intent request = VpnService.prepare(this);
        if (request != null) startActivityForResult(request, 1);
        else onActivityResult(1, RESULT_OK, null);
    }

    @Override protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode == 1 && resultCode == RESULT_OK)
            startForegroundService(new Intent(this, TestVpn.class).putExtra("discovery", getIntent().getBooleanExtra("discovery", false)));
        finish();
    }
}
