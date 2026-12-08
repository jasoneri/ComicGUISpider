## 1. Deduplication and Identifier Explained

### Example

1. `http://jm-comic1.html` "Full Bloom"
2. `http://jm-comic2.html` "Full Bloom"
3. `http://wnacg-comic1.html` "Full Bloom"

> [!Info] Example: `comic1` and `comic2` are two work IDs from `jm`, and the third `comic1` is a work ID from `wnacg`.

#### Scenario: Default (both off)

Because #1 and #2 share the same title, #1 will be overwritten by #2 after downloading since they map to the same directory path. The same applies to #3.

#### Scenario: Deduplication ✅

Selecting #1 computes `md5('jm'+'comic1')=md5_1`. Since `md5_1` is not in the table, it downloads to `<save_dir>.../Full Bloom`.  
Downloading #1 again finds `md5_1` already in the table and skips it.  
Selecting #2 computes `md5('jm'+'comic2')=md5_2`. Since `md5_2` is not in the table, it records it and overwrites `<save_dir>.../Full Bloom`.  
Selecting #3 computes `md5('wnacg'+'comic1')=md5_3`. Since `md5_3` is not in the table, it records it and overwrites `<save_dir>.../Full Bloom`.

#### Scenario: Add Identifier ❌

Whether deduplication is enabled or not, if the target directory already exists, it gets overwritten.

#### Scenario: Add Identifier ✅

Appends `spider_name` + unique work ID to the folder name. Downloading all three items above produces:

+ `<save_dir>.../Full Bloom[jm-comic1]`
+ `<save_dir>.../Full Bloom[jm-comic2]`
+ `<save_dir>.../Full Bloom[wnacg-comic1]`

---------

### Additional Notes

#### 1. IDs are custom-defined

IDs like `comic1` are only examples — the actual format is defined by the spider implementation.  
For example, `md5('kaobei'+Frieren+Chapter1)=id` can be used for regular manga deduplication, where each chapter task maps to that ID.

#### 2. When a site moves the same work from `url` to `url2`

Since this situation is uncommon in practice, downloading it again in those rare cases is acceptable.
