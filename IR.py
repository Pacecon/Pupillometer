import lgpio
import time

class IRController:
    def __init__(self):
        self.chip = None
        self.IR_LED_PIN = 13
        self.FLASH_LED_PIN = 19

    def setup(self):
        """
        Opens the GPIO chip and claims the output pins.
        This should be called before any other hardware function.
        """
        try:
            self.chip = lgpio.gpiochip_open(0)
            lgpio.gpio_claim_output(self.chip, self.IR_LED_PIN)
            lgpio.gpio_claim_output(self.chip, self.FLASH_LED_PIN)
            print("IR Controller: GPIO setup complete.")
        except lgpio.error as e:
            print(f"Error setting up GPIO: {e}")
            # If setup fails, cleanup whatever might have been opened
            self.cleanup()
            raise

    def turn_on_ir(self):
        if self.chip is not None:
            lgpio.gpio_write(self.chip, self.IR_LED_PIN, 1)

    def turn_off_ir(self):
        if self.chip is not None:
            lgpio.gpio_write(self.chip, self.IR_LED_PIN, 0)

    def blink_flash(self, duration=0.1, brightness=30):
        """
        Blinks the flash LED with dimming using software PWM.
        """
        if self.chip is None:
            print("Error: GPIO not setup. Cannot blink flash.")
            return

        PWM_FREQ = 1000  # Hz
        period = 0.3 / PWM_FREQ
        on_time = period * (brightness / 100.0)
        on_time = 0.2
        off_time = period - on_time
        duration = 0.1
        end_time = time.time() + duration
        while time.time() < end_time:
            lgpio.gpio_write(self.chip, self.FLASH_LED_PIN, 1)
            time.sleep(on_time)
            lgpio.gpio_write(self.chip, self.FLASH_LED_PIN, 0)
            time.sleep(off_time)
    
    def cleanup(self):
        """
        Releases the GPIO resources.
        This should be called when the test is finished.
        """
        if self.chip is not None:
            # Turn off LEDs before cleanup
            self.turn_off_ir()
            lgpio.gpio_write(self.chip, self.FLASH_LED_PIN, 0)
            # Close the chip handle
            lgpio.gpiochip_close(self.chip)
            self.chip = None
            print("IR Controller: GPIO cleanup complete.")
