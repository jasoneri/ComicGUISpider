# 🔎 Aggregate Search

## Usage

Collect a batch of search terms through one of the input methods below, display all search result lists together in a single preview window,  
and proceed with the normal selection and download flow.

<ConcurrentImages>
<table><tbody>
  <tr>
    <td><img src="{{URL_IMG}}/file/cgs/1772895430400_ags.gif"></td>
  </tr>  
</tbody></table>
</ConcurrentImages>

### Input

#### 1. Task Text File

::: tip Format: one search term per line
:::
The task file has built-in state management: once you select and download items, the corresponding selected lines are removed from the file. You can continuously feed search terms into this file using tools such as a Langbot bot.  
👉 Click the `from File` button.

#### 2. Clipboard

::: warning Requires `Ditto` / `Maccy`
Install a clipboard manager ([see Prerequisites](/en/feat/clip)) and [configure `clip_db`](/en/config/#clip-db), otherwise this button will not appear.
:::

Reads the latest N entries from the clipboard.  
👉 Adjust the read count, then click the `from Clipboard` button.

#### 3. QQ Message Copy

Hold left-click to drag-select messages in a QQ chat window, click Copy, then return to `aggrSearch` in CGS.  
👉 Click the `from qq` button.

#### 4. Extensible

See [utils/ags/extractor.py](https://github.com/jasoneri/ComicGUISpider/blob/GUI/utils/ags/extractor.py) and follow the `qq` implementation as a reference.

### Search Term List

After loading the search term list from an input source, you can:

- Uncheck individual entries
- Edit a single search term directly in its text box
- Click the restore button on the right to revert to the raw text (before internal parser cleanup)

👉 Finally, click `Run` to enter the standard preview window selection and download workflow.

## Other

### Feature Notes

- Currently only supports aggregating `search API` queries
- Pagination is not supported

### [🔗 Supported Sites](/en/feat/#applicability)
