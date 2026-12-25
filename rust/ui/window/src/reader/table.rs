//! A table's rows under its first one, which stays in sight: only the rows he sees are made.

use std::rc::Rc;

use gpui_kit::prelude::*;
use gpui_kit::*;

use super::long::{long, Placed, Seen};
use crate::theme::Theme;

const ROW: f32 = 32.0;
/// A letter's width, near enough to size a column by the longest of its first fields.
const LETTER: f32 = 7.6;
const COLUMN: (f32, f32) = (64.0, 360.0);
const SAMPLE: usize = 400;
/// The most columns made: a wider table is no table he reads.
const COLUMNS: usize = 256;

pub struct Table {
    rows: Rc<Vec<Vec<String>>>,
    /// Where each column begins, then where the last one ends.
    columns: Rc<Vec<f32>>,
}

/// Where the columns of `rows` begin, after the numbers of the rows; then where the last one ends.
fn columns(rows: &[Vec<String>]) -> Vec<f32> {
    let many = rows.iter().map(Vec::len).max().unwrap_or_default().min(COLUMNS);
    let mut at = (rows.len().to_string().len() as f32 * LETTER + 24.0).max(40.0);
    let mut columns = vec![at];
    for column in 0..many {
        let longest = rows.iter().take(SAMPLE).filter_map(|row| row.get(column)).map(|field| field.chars().count()).max().unwrap_or_default();
        at += (longest as f32 * LETTER + 24.0).clamp(COLUMN.0, COLUMN.1);
        columns.push(at);
    }
    columns
}

impl Table {
    pub fn new(rows: Vec<Vec<String>>) -> Self {
        Self { columns: Rc::new(columns(&rows)), rows: Rc::new(rows) }
    }

    /// `under`: how much of the top of what scrolls it other keys take.
    pub fn draw(&self, theme: &Theme, scroll: &ScrollHandle, under: f32) -> impl IntoElement {
        let (rows, columns, theme) = (self.rows.clone(), self.columns.clone(), theme.clone());
        let (many, wide) = (rows.len(), columns.last().copied().unwrap_or_default());
        let make = move |seen: Seen, _: &mut Window, _: &mut App| -> Vec<Placed> {
            let row = |at: usize| {
                let (colour, head) = (theme.colour, at == 0);
                let cells = rows[at].iter().take(COLUMNS).enumerate().map(|(column, field)| {
                    div().absolute().top_0().left(px(columns[column])).w(px(columns[column + 1] - columns[column])).h(px(ROW)).px(px(12.0)).line_height(px(ROW)).truncate().border_l_1().border_color(colour.border_weak).child(field.lines().next().unwrap_or_default().to_owned())
                });
                let number = if head { String::new() } else { at.to_string() };
                div()
                    .relative()
                    .w_full()
                    .h(px(ROW))
                    .border_b_1()
                    .border_color(colour.border_weak)
                    .bg(if head { colour.raised } else { colour.panel })
                    .text_color(if head { colour.text_strong } else { colour.text })
                    .when(head, |row| row.font_weight(FontWeight::SEMIBOLD))
                    .child(div().w(px(columns[0])).pr(px(8.0)).line_height(px(ROW)).text_right().text_color(colour.text_weak).child(number))
                    .children(cells)
            };
            let first = ((seen.top / ROW).max(0.0) as usize).clamp(1, rows.len());
            let last = ((seen.bottom / ROW).ceil().max(0.0) as usize).clamp(first, rows.len());
            let mut placed: Vec<Placed> = (first..last).map(|at| (point(px(0.0), px(at as f32 * ROW)), row(at).into_any_element())).collect();
            let head = (seen.top + under).clamp(0.0, (rows.len() - 1) as f32 * ROW);
            placed.push((point(px(0.0), px(head)), row(0).into_any_element()));
            placed
        };
        div().id("table").w_full().overflow_x_scroll().restrict_scroll_to_axis().when(many > 0, |table| table.child(long(scroll, move |_, _, _| many as f32 * ROW, make).w_full().min_w(px(wide))))
    }
}

#[cfg(test)]
mod tests {
    use super::{columns, COLUMN};

    #[test]
    fn a_column_is_as_wide_as_what_it_holds_within_bounds() {
        let row = |fields: &[&str]| fields.iter().map(|field| (*field).to_owned()).collect::<Vec<_>>();
        let places = columns(&[row(&["a", "name"]), row(&["1", &"x".repeat(900), "past the first row's"])]);
        assert_eq!(places.len(), 4);
        assert_eq!((places[1] - places[0], places[2] - places[1]), COLUMN);
        assert_eq!(columns(&[]).len(), 1);
    }
}
