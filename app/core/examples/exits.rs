//! The SDK in a few lines: the network this person joined (by the app or by `qalby join`), its exits, and
//! a move to one of them. Run with the tunnel up: cargo run -p awgscale-client --example exits [<number>]

use awgscale_client::api::Destination;
use awgscale_client::device::Device;

#[tokio::main(flavor = "current_thread")]
async fn main() -> Result<(), awgscale_client::Error> {
    let device = Device::on_computer(Device::usual_directory()?);
    let profile = device.saved()?;
    println!("{} as {}: VPN {:?}", profile.host, profile.name, device.report().state);
    for exit in device.exits().await? {
        println!("{:>2} {} {}", exit.index, exit.name, exit.country.unwrap_or_default());
    }
    if let Some(index) = std::env::args().nth(1).and_then(|word| word.parse().ok()) {
        device.choose(Destination::Exit(index)).await?;
    }
    Ok(())
}
