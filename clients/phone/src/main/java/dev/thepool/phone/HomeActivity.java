package dev.thepool.phone;

import android.app.Activity;
import android.content.Intent;
import android.graphics.Color;
import android.graphics.Typeface;
import android.os.Bundle;
import android.util.TypedValue;
import android.view.Gravity;
import android.widget.Button;
import android.widget.FrameLayout;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.TextView;

/** What the Pool opens on: Wave (a harness on one machine) or the Public Pool (the whole book). */
public class HomeActivity extends Activity {
    int dp(float v) {
        return (int) TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_DIP, v, getResources().getDisplayMetrics());
    }

    @Override protected void onCreate(Bundle state) {
        super.onCreate(state);
        getWindow().setStatusBarColor(MainActivity.BG);
        getWindow().setNavigationBarColor(MainActivity.BG);
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(MainActivity.BG);

        FrameLayout header = new FrameLayout(this);
        ImageView banner = new ImageView(this);
        banner.setImageResource(R.drawable.banner);
        banner.setScaleType(ImageView.ScaleType.CENTER_CROP);
        header.addView(banner, new FrameLayout.LayoutParams(-1, -1));
        TextView title = new TextView(this);
        title.setText("The Pool");
        title.setTextColor(Color.WHITE);
        title.setTextSize(30);
        title.setTypeface(Typeface.SERIF, Typeface.BOLD);
        title.setShadowLayer(8, 0, 0, Color.BLACK);
        header.addView(title, new FrameLayout.LayoutParams(-2, -2, Gravity.CENTER));
        root.addView(header, new LinearLayout.LayoutParams(-1, dp(160)));

        LinearLayout choices = new LinearLayout(this);
        choices.setOrientation(LinearLayout.VERTICAL);
        choices.setPadding(dp(24), dp(32), dp(24), dp(24));
        choices.addView(choice("Wave", "The waves open now, to continue or close, or a new one with a machine's "
                + "own Claude Code, Codex or Inkling", new Intent(this, WavesActivity.class)));
        choices.addView(choice("Public Pool", "The whole book: every machine and agent",
                new Intent(this, MainActivity.class).putExtra(MainActivity.MODE, MainActivity.PUBLIC)));
        root.addView(choices, new LinearLayout.LayoutParams(-1, 0, 1));
        setContentView(root);
    }

    LinearLayout choice(String name, String about, Intent open) {
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        Button go = new Button(this);
        go.setText(name);
        go.setTextSize(20);
        go.setAllCaps(false);
        go.setOnClickListener(v -> startActivity(open));
        box.addView(go, new LinearLayout.LayoutParams(-1, dp(72)));
        TextView line = new TextView(this);
        line.setText(about);
        line.setTextColor(MainActivity.DIM);
        line.setTextSize(13);
        line.setPadding(dp(4), dp(4), dp(4), dp(24));
        box.addView(line);
        return box;
    }
}
