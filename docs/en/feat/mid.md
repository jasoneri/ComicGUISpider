# 🀄️ CGSMid

::: tip Long-term experimental feature — [Mid Dev Board](https://share.101114105.xyz/s/t7F2ZlBNiaxYSEshDVrp_g/)
:::

An automation system that manages actions and decisions driven by rules (Mid).  
Execution order: `top to bottom` within each lane, and `left to right` across lanes.

![mid]({{URL_IMG}}/file/screenshots/1771752003264_mid.png)

::: warning Regular manga preview is incompatible with the CGSMid workflow
:::

## Usage

### 1. Create / Switch Workflows

Enter a name in the top-right dropdown to create a new workflow, or pick an existing one to switch.  
Click 💾 Save to persist changes, or 🗑️ Delete to remove the current workflow.

### 2. Add Rules

Browse available rules grouped by Lane in the **Rule Library** on the right, and click `+` to add one to the corresponding Lane on the canvas.

- Click a rule button on the canvas → the right side switches to the **Detail Panel**, where you can view or edit parameters
- Use the ↑↓ controls in the Detail Panel to reorder rules within the same Lane, and ✕ to remove a rule
- Click an empty area of the canvas to return to the Rule Library

### 3. Enable Automation

Toggling the switch shows two options:

- **Take effect after saving** — automatically runs configured rules the next time you enter each stage
- **Activate now** — click the ▶ button in the prompt to start running from the "Select Site" stage

::: tip While running, the canvas highlights the active Lane
The ▶ button next to each Lane lets you manually trigger that Lane's rules.
:::

## Lanes and Timeline

The nodes along the bottom of the canvas correspond to the five decision stages of the download flow:

| Lane | Stage | Timeline Value |
|------|------|------------|
| A | Select Site | 90 |
| B | Enter Search | 100 |
| C | Select Books | 210 |
| D | Select Episodes | 310 |
| E | Post-process | 600 |

Once attached to a Lane, rules execute automatically in priority order when the workflow reaches that stage.

## Built-in Rules

| Tag | Name | Lane | Description |
|------|------|------|------|
| C1 | Select First n Books | C | Selects the first `n` books; configurable via the `num` parameter |
| D1 | Select Latest n Episode | D | Selects the latest `n` episodes; configurable via the `num` parameter |
| E1 | To CBZ | E | Converts downloads to CBZ format after completion |

::: details Workflow State Machine
```
IDLE ──▶ RUNNING ──▶ WAITING (awaiting Lane execution)
  ▲                      │
  │        ◀─────────────┘
  │      Rule finished
  └──── FINISHED reset
```
:::
