//! Three-way merges. A conflict always carries the complete local original, never markers.
use std::collections::{BTreeMap, BTreeSet};
use vj_model::{
    list::{self, Item, List},
    note, Kind,
};
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Merge {
    pub content: Vec<u8>,
    pub local_conflict: Option<Vec<u8>>,
}
fn conflict(local: &[u8], remote: &[u8]) -> Merge {
    Merge {
        content: remote.to_vec(),
        local_conflict: Some(local.to_vec()),
    }
}
pub fn merge(
    kind: Kind,
    base: &[u8],
    local: &[u8],
    remote: &[u8],
    local_server_time: i64,
    remote_server_time: i64,
) -> Merge {
    if local == remote || local == base {
        return Merge {
            content: remote.to_vec(),
            local_conflict: None,
        };
    }
    if remote == base {
        return Merge {
            content: local.to_vec(),
            local_conflict: None,
        };
    }
    if kind == Kind::Attachment {
        return conflict(local, remote);
    }
    let (Ok(b), Ok(l), Ok(r)) = (
        std::str::from_utf8(base),
        std::str::from_utf8(local),
        std::str::from_utf8(remote),
    ) else {
        return conflict(local, remote);
    };
    if kind == Kind::List {
        return merge_list(b, l, r, local_server_time, remote_server_time)
            .unwrap_or_else(|| conflict(local, remote));
    }
    let (Ok(b), Ok(l), Ok(r)) = (note::parse(b), note::parse(l), note::parse(r)) else {
        return conflict(local, remote);
    };
    // diffy conservatively conflicts on touching line replacements. A position-stable
    // fallback is safe only when every changed line slot is disjoint or identical.
    match diffy::merge(b.body, l.body, r.body)
        .or_else(|_| merge_line_slots(b.body, l.body, r.body).ok_or(()))
    {
        Ok(body) => {
            let fm = note::merge_frontmatter(&b.frontmatter, &l.frontmatter, &r.frontmatter);
            let text = if b.has_frontmatter || l.has_frontmatter || r.has_frontmatter {
                note::render(&fm, &body).ok()
            } else {
                Some(body)
            };
            text.map(|s| Merge {
                content: s.into_bytes(),
                local_conflict: None,
            })
            .unwrap_or_else(|| conflict(local, remote))
        }
        Err(_) => conflict(local, remote),
    }
}
fn merge_line_slots(base: &str, local: &str, remote: &str) -> Option<String> {
    let b: Vec<_> = base.split_inclusive('\n').collect();
    let l: Vec<_> = local.split_inclusive('\n').collect();
    let r: Vec<_> = remote.split_inclusive('\n').collect();
    if b.len() != l.len() || b.len() != r.len() {
        return None;
    }
    let mut out = String::new();
    for ((b, l), r) in b.into_iter().zip(l).zip(r) {
        out.push_str(if l == r || r == b {
            l
        } else if l == b {
            r
        } else {
            return None;
        });
    }
    Some(out)
}
fn field<T: Clone + Eq>(b: &T, l: &T, r: &T, prefer_local: bool, clash: &mut bool) -> T {
    if l == b || l == r {
        r.clone()
    } else if r == b {
        l.clone()
    } else {
        *clash = true;
        if prefer_local {
            l.clone()
        } else {
            r.clone()
        }
    }
}
fn merge_list(b: &str, l: &str, r: &str, lt: i64, rt: i64) -> Option<Merge> {
    let (b, l, r) = (
        List::parse(b).ok()?,
        List::parse(l).ok()?,
        List::parse(r).ok()?,
    );
    let maps = |x: &List| {
        x.items
            .iter()
            .map(|i| (i.id.clone(), i.clone()))
            .collect::<BTreeMap<_, _>>()
    };
    let (bm, lm, rm) = (maps(&b), maps(&l), maps(&r));
    let ids: BTreeSet<_> = bm
        .keys()
        .chain(lm.keys())
        .chain(rm.keys())
        .cloned()
        .collect();
    let mut out = Vec::new();
    let mut clash = false;
    let prefer_local = lt > rt;
    for id in ids {
        let item = match (bm.get(&id), lm.get(&id), rm.get(&id)) {
            (Some(base), Some(local), Some(remote)) => Some(Item {
                id: id.clone(),
                note: field(
                    &base.note,
                    &local.note,
                    &remote.note,
                    prefer_local,
                    &mut clash,
                ),
                text: field(
                    &base.text,
                    &local.text,
                    &remote.text,
                    prefer_local,
                    &mut clash,
                ),
                checked: field(
                    &base.checked,
                    &local.checked,
                    &remote.checked,
                    prefer_local,
                    &mut clash,
                ),
                section: field(
                    &base.section,
                    &local.section,
                    &remote.section,
                    prefer_local,
                    &mut clash,
                ),
                order: base.order,
            }),
            (Some(base), Some(edited), None) | (Some(base), None, Some(edited)) => {
                // Order-only changes count as edits too. Never throw away an edited item.
                if base == edited {
                    None
                } else {
                    Some(edited.clone())
                }
            }
            (None, Some(local), Some(remote)) => {
                if local != remote {
                    clash = true;
                }
                Some(if prefer_local {
                    local.clone()
                } else {
                    remote.clone()
                })
            }
            (_, Some(i), None) | (_, None, Some(i)) => Some(i.clone()),
            _ => None,
        };
        if let Some(item) = item {
            out.push(item);
        }
    }
    let mut sections = vec![String::new()];
    // The order of whichever side changed it, the server's if both did.
    let (first, second) = if r.sections == b.sections {
        (&l.sections, &r.sections)
    } else {
        (&r.sections, &l.sections)
    };
    for section in first.iter().chain(second) {
        // Gone from one side only: that side removed it, or the other made it.
        let kept = !b.sections.contains(section)
            || (l.sections.contains(section) && r.sections.contains(section))
            || out.iter().any(|i| &i.section == section);
        if kept && !sections.contains(section) {
            sections.push(section.clone());
        }
    }
    for item in &out {
        if !sections.contains(&item.section) {
            sections.push(item.section.clone());
        }
    }
    let mut sorted = Vec::new();
    for section in &sections {
        let items: Vec<_> = out
            .iter()
            .filter(|i| &i.section == section)
            .cloned()
            .collect();
        let sequence = |x: &List| {
            x.items
                .iter()
                .filter(|i| &i.section == section && items.iter().any(|j| j.id == i.id))
                .map(|i| i.id.clone())
                .collect::<Vec<_>>()
        };
        let (order, cycle) = merge_order(
            &sequence(&b),
            &sequence(&l),
            &sequence(&r),
            &items,
            prefer_local,
        );
        clash |= cycle;
        for id in order {
            if let Some(i) = items.iter().find(|i| i.id == id) {
                sorted.push(i.clone());
            }
        }
    }
    let fm = note::merge_frontmatter(&b.frontmatter, &l.frontmatter, &r.frontmatter);
    let mut extras = r.extra_order.clone();
    extras.extend(l.extra_order.clone());
    let text = list::render_ordered(&fm, &extras, &sections, &sorted).ok()?;
    Some(Merge {
        content: text.into_bytes(),
        local_conflict: clash.then(|| l.to_source().as_bytes().to_vec()),
    })
}
/// Combine new adjacency constraints; retain base edges only when they introduce no cycle.
fn merge_order(
    base: &[String],
    local: &[String],
    remote: &[String],
    items: &[Item],
    prefer_local: bool,
) -> (Vec<String>, bool) {
    let nodes: BTreeSet<_> = items.iter().map(|i| i.id.clone()).collect();
    let edges = |x: &[String]| {
        x.windows(2)
            .map(|w| (w[0].clone(), w[1].clone()))
            .collect::<BTreeSet<_>>()
    };
    let be = edges(base);
    let mut changed = edges(local);
    changed.extend(edges(remote));
    changed.retain(|e| !be.contains(e));
    let preference = if prefer_local { local } else { remote };
    let topo = |e: &BTreeSet<(String, String)>| -> Option<Vec<String>> {
        let mut remaining = nodes.clone();
        let mut result = Vec::new();
        while !remaining.is_empty() {
            let next = remaining
                .iter()
                .filter(|n| !e.iter().any(|(a, b)| b == *n && remaining.contains(a)))
                .min_by_key(|n| {
                    (
                        preference
                            .iter()
                            .position(|p| p == *n)
                            .unwrap_or(usize::MAX),
                        (*n).clone(),
                    )
                })
                .cloned()?;
            remaining.remove(&next);
            result.push(next);
        }
        Some(result)
    };
    if topo(&changed).is_none() {
        let mut order = preference.to_vec();
        for id in nodes {
            if !order.contains(&id) {
                order.push(id);
            }
        }
        return (order, true);
    }
    for edge in be {
        changed.insert(edge.clone());
        if topo(&changed).is_none() {
            changed.remove(&edge);
        }
    }
    (topo(&changed).unwrap_or_default(), false)
}
#[cfg(test)]
mod tests {
    use super::*;
    fn list(s: &str) -> String {
        format!("---\ntype: list\ntitle: List\n---\n## One\n{s}")
    }
    fn txt(m: Merge) -> String {
        String::from_utf8(m.content).unwrap()
    }
    #[test]
    fn nonoverlap_notes() {
        assert_eq!(
            txt(merge(
                Kind::Note,
                b"a\nb\nc\n",
                b"A\nb\nc\n",
                b"a\nb\nC\n",
                0,
                1
            )),
            "A\nb\nC\n"
        );
    }
    #[test]
    fn overlapping_notes_keep_both() {
        let m = merge(Kind::Note, b"a\n", b"local\n", b"remote\n", 0, 1);
        assert_eq!(m.content, b"remote\n");
        assert_eq!(m.local_conflict.unwrap(), b"local\n");
    }
    #[test]
    fn note_frontmatter_per_key() {
        let b = b"---\na: 1\nb: 2\n---\nbody\n";
        let l = b"---\na: 3\nb: 2\n---\nbody\n";
        let r = b"---\na: 1\nb: 4\n---\nbody\n";
        let text = txt(merge(Kind::Note, b, l, r, 0, 1));
        assert!(text.contains("a: 3"));
        assert!(text.contains("b: 4"));
    }
    #[test]
    fn independent_item_fields() {
        let b = list("- [ ] Milk ^abc123\n- [ ] Egg ^def456\n");
        let l = b.replace("Milk", "Oat milk");
        let r = b.replace("[ ] Egg", "[x] Egg");
        let m = merge(Kind::List, b.as_bytes(), l.as_bytes(), r.as_bytes(), 0, 1);
        assert!(m.local_conflict.is_none());
        let s = txt(m);
        assert!(s.contains("Oat milk"));
        assert!(s.contains("[x] Egg"));
    }
    #[test]
    fn same_item_check_and_rename() {
        let b = list("- [ ] Milk ^abc123\n");
        let l = b.replace("Milk", "Oat milk");
        let r = b.replace("[ ]", "[x]");
        let s = txt(merge(
            Kind::List,
            b.as_bytes(),
            l.as_bytes(),
            r.as_bytes(),
            0,
            1,
        ));
        assert!(s.contains("[x] Oat milk"));
    }
    #[test]
    fn edit_beats_item_delete() {
        let b = list("- [ ] Milk ^abc123\n");
        let l = b.replace("Milk", "Oat milk");
        let r = list("");
        assert!(txt(merge(
            Kind::List,
            b.as_bytes(),
            l.as_bytes(),
            r.as_bytes(),
            0,
            1
        ))
        .contains("Oat milk"));
    }
    #[test]
    fn sections_changed_on_both_sides() {
        let b = list("## Produce\n- [ ] Kale ^abc123\n## Dairy\n## Frozen\n");
        let l = list("## Fruit\n- [ ] Kale ^abc123\n## Dairy\n## Frozen\n## Bakery\n");
        let r = list("## Dairy\n## Produce\n- [x] Kale ^abc123\n");
        let s = txt(merge(
            Kind::List,
            b.as_bytes(),
            l.as_bytes(),
            r.as_bytes(),
            0,
            1,
        ));
        // Renamed and one added here; Frozen removed and Dairy moved up there.
        // ("One" is list()'s own.)
        assert_eq!(
            List::parse(&s).unwrap().sections,
            ["One", "Dairy", "Fruit", "Bakery"]
        );
        assert!(s.contains("[x] Kale"));
    }
    #[test]
    fn move_and_edit() {
        let b = list("- [ ] Milk ^abc123\n\n## Two\n");
        let l = list("\n## Two\n- [ ] Milk ^abc123\n");
        let r = b.replace("Milk", "Oat milk");
        let s = txt(merge(
            Kind::List,
            b.as_bytes(),
            l.as_bytes(),
            r.as_bytes(),
            0,
            1,
        ));
        assert_eq!(List::parse(&s).unwrap().items[0].section, "Two");
        assert!(s.contains("Oat milk"));
    }
    #[test]
    fn same_field_timestamp_and_copy() {
        let b = list("- [ ] Milk ^abc123\n");
        let l = b.replace("Milk", "LOCAL");
        let r = b.replace("Milk", "REMOTE");
        let m = merge(Kind::List, b.as_bytes(), l.as_bytes(), r.as_bytes(), 10, 20);
        assert!(String::from_utf8_lossy(&m.content).contains("REMOTE"));
        assert_eq!(m.local_conflict.unwrap(), l.as_bytes());
    }
    #[test]
    fn independent_reorders() {
        let b = list("- [ ] A ^aaaaaa\n- [ ] B ^bbbbbb\n- [ ] C ^cccccc\n- [ ] D ^dddddd\n");
        let l = list("- [ ] B ^bbbbbb\n- [ ] A ^aaaaaa\n- [ ] C ^cccccc\n- [ ] D ^dddddd\n");
        let r = list("- [ ] A ^aaaaaa\n- [ ] B ^bbbbbb\n- [ ] D ^dddddd\n- [ ] C ^cccccc\n");
        let m = merge(Kind::List, b.as_bytes(), l.as_bytes(), r.as_bytes(), 0, 1);
        assert!(m.local_conflict.is_none());
        let s = txt(m);
        let order: Vec<_> = List::parse(&s)
            .unwrap()
            .items
            .into_iter()
            .map(|i| i.text)
            .collect();
        assert!(order.iter().position(|s| s == "B") < order.iter().position(|s| s == "A"));
        assert!(order.iter().position(|s| s == "D") < order.iter().position(|s| s == "C"));
    }
    proptest::proptest! {
        #[test] fn no_silent_note_loss(local in "[a-z]{1,50}",remote in "[A-Z]{1,50}") {
            let m=merge(Kind::Note,b"base",local.as_bytes(),remote.as_bytes(),0,1);
            let all=[m.content,m.local_conflict.unwrap_or_default()].concat();
            let all=String::from_utf8_lossy(&all);
            proptest::prop_assert!(all.contains(&local));proptest::prop_assert!(all.contains(&remote));
        }
        #[test] fn unchanged_side_preserves_bytes(raw in proptest::collection::vec(proptest::num::u8::ANY,0..1000)) {
            let m=merge(Kind::Attachment,b"base",b"base",&raw,0,1);proptest::prop_assert_eq!(m.content,raw);proptest::prop_assert!(m.local_conflict.is_none());
        }
        #[test] fn independent_list_adds_survive(a in "[a-z]{1,30}",b in "[A-Z]{1,30}") {
            let base=list("");let l=list(&format!("- [ ] {a} ^aaaaaa\n"));let r=list(&format!("- [ ] {b} ^bbbbbb\n"));
            let m=merge(Kind::List,base.as_bytes(),l.as_bytes(),r.as_bytes(),0,1);let s=String::from_utf8(m.content).unwrap();
            proptest::prop_assert!(s.contains(&a));proptest::prop_assert!(s.contains(&b));proptest::prop_assert!(List::parse(&s).is_ok());
        }
    }
}

#[cfg(test)]
mod adjacent_regressions {
    use super::*;
    #[test]
    fn adjacent_independent_replacements_merge_without_conflict() {
        let m = merge(Kind::Note, b"A\nB\n", b"local A\nB\n", b"A\nweb B\n", 0, 1);
        assert_eq!(m.content, b"local A\nweb B\n");
        assert!(m.local_conflict.is_none());
    }
    #[test]
    fn same_line_disagreement_still_keeps_full_local_conflict() {
        let m = merge(
            Kind::Note,
            b"A\nB\n",
            b"local A\nB\n",
            b"remote A\nB\n",
            0,
            1,
        );
        assert_eq!(m.local_conflict, Some(b"local A\nB\n".to_vec()));
    }
    proptest::proptest! {
     #[test]fn disjoint_slots_preserve_both_edits(a in "[a-z]{1,40}",b in "[a-z]{1,40}") {
      let local=format!("local:{a}\nB\n");let remote=format!("A\nremote:{b}\n");
      let m=merge(Kind::Note,b"A\nB\n",local.as_bytes(),remote.as_bytes(),0,1);
      proptest::prop_assert_eq!(m.content,format!("local:{a}\nremote:{b}\n").into_bytes());
      proptest::prop_assert!(m.local_conflict.is_none());
     }
    }
}
