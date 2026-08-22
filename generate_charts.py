"""
Generate test result charts for the PPT presentation.
"""
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.patches as mpatches
import numpy as np
import os

OUTPUT_DIR = os.path.dirname(os.path.abspath(__file__))

# ── Chart 1: Test Results Pie Chart (Passed vs Failed) ──
fig, ax = plt.subplots(figsize=(7, 5))
labels = ['Passed (18)', 'Failed (5)']
sizes = [18, 5]
colors = ['#2ecc71', '#e74c3c']
explode = (0.03, 0.08)
wedges, texts, autotexts = ax.pie(sizes, labels=labels, colors=colors,
                                   explode=explode, autopct='%1.1f%%',
                                   startangle=90, textprops={'fontsize': 14})
for t in autotexts:
    t.set_fontweight('bold')
    t.set_color('white')
    t.set_fontsize(15)
ax.set_title('Test Case Results — Initial Run', fontsize=18, fontweight='bold',
             color='#333333', pad=20)
# Add subtitle
fig.text(0.5, 0.02, 'Total Test Cases: 23  |  Pass Rate: 78.3% → 100% after fixes',
         ha='center', fontsize=11, color='#666666')
plt.tight_layout()
plt.savefig(os.path.join(OUTPUT_DIR, 'chart_pie_results.png'), dpi=200, bbox_inches='tight',
            facecolor='white')
plt.close()
print("[OK] chart_pie_results.png")


# ── Chart 2: Test Category Bar Chart ──
fig, ax = plt.subplots(figsize=(8, 5))
categories = ['Unit\nTesting', 'Integration\nTesting', 'System\nTesting', 'Concurrency\nTesting']
passed = [6, 5, 4, 3]
failed = [1, 1, 2, 1]

x = np.arange(len(categories))
width = 0.35

bars1 = ax.bar(x - width/2, passed, width, label='Passed', color='#2ecc71', edgecolor='white', linewidth=1.5)
bars2 = ax.bar(x + width/2, failed, width, label='Failed (Fixed)', color='#e74c3c', edgecolor='white', linewidth=1.5)

ax.set_ylabel('Number of Test Cases', fontsize=13, color='#333333')
ax.set_title('Test Results by Category', fontsize=18, fontweight='bold', color='#333333', pad=15)
ax.set_xticks(x)
ax.set_xticklabels(categories, fontsize=11, color='#444444')
ax.legend(fontsize=12, loc='upper right')
ax.set_ylim(0, 9)
ax.spines['top'].set_visible(False)
ax.spines['right'].set_visible(False)
ax.spines['left'].set_color('#cccccc')
ax.spines['bottom'].set_color('#cccccc')
ax.tick_params(colors='#666666')

# Add value labels on bars
for bar in bars1:
    height = bar.get_height()
    ax.text(bar.get_x() + bar.get_width()/2., height + 0.1,
            f'{int(height)}', ha='center', va='bottom', fontweight='bold', color='#2ecc71', fontsize=12)
for bar in bars2:
    height = bar.get_height()
    ax.text(bar.get_x() + bar.get_width()/2., height + 0.1,
            f'{int(height)}', ha='center', va='bottom', fontweight='bold', color='#e74c3c', fontsize=12)

plt.tight_layout()
plt.savefig(os.path.join(OUTPUT_DIR, 'chart_bar_categories.png'), dpi=200, bbox_inches='tight',
            facecolor='white')
plt.close()
print("[OK] chart_bar_categories.png")


# ── Chart 3: Final Pass Rate After Fixing ──
fig, ax = plt.subplots(figsize=(7, 5))
labels = ['All Passed (23)', 'Failed (0)']
sizes = [23, 0.3]  # Small sliver for visual
colors = ['#2ecc71', '#eeeeee']
wedges, texts, autotexts = ax.pie(sizes, labels=['All 23 Passed ✓', ''],
                                   colors=colors, autopct='',
                                   startangle=90, textprops={'fontsize': 14, 'fontweight': 'bold'})
# Center text
ax.text(0, 0, '100%', ha='center', va='center', fontsize=42, fontweight='bold', color='#2ecc71')
ax.set_title('Final Pass Rate — After Bug Fixes', fontsize=18, fontweight='bold',
             color='#333333', pad=20)
fig.text(0.5, 0.02, 'All 5 failed test cases were fixed and retested successfully',
         ha='center', fontsize=11, color='#666666')
plt.tight_layout()
plt.savefig(os.path.join(OUTPUT_DIR, 'chart_final_pass.png'), dpi=200, bbox_inches='tight',
            facecolor='white')
plt.close()
print("[OK] chart_final_pass.png")


# ── Chart 4: Defect Resolution Timeline ──
fig, ax = plt.subplots(figsize=(8, 4.5))
defects = ['TC-19\nNeg. Qty', 'TC-20\nDup. Session', 'TC-21\nEmpty PIN',
           'TC-22\nRace Cond.', 'TC-23\nRounding']
found_day = [1, 2, 2, 3, 4]
fixed_day = [1, 2, 3, 4, 4]

ax.barh(defects, fixed_day, color='#2ecc71', edgecolor='white', linewidth=1.5, label='Fixed (Day)')
ax.barh(defects, found_day, color='#e74c3c', edgecolor='white', linewidth=1.5, label='Found (Day)')

ax.set_xlabel('Testing Day', fontsize=13, color='#333333')
ax.set_title('Defect Discovery & Resolution Timeline', fontsize=16, fontweight='bold', color='#333333', pad=15)
ax.legend(fontsize=11, loc='lower right')
ax.spines['top'].set_visible(False)
ax.spines['right'].set_visible(False)
ax.spines['left'].set_color('#cccccc')
ax.spines['bottom'].set_color('#cccccc')
ax.tick_params(colors='#666666')
ax.set_xlim(0, 5.5)

plt.tight_layout()
plt.savefig(os.path.join(OUTPUT_DIR, 'chart_defect_timeline.png'), dpi=200, bbox_inches='tight',
            facecolor='white')
plt.close()
print("[OK] chart_defect_timeline.png")

print("\n[DONE] All 4 charts generated successfully!")
